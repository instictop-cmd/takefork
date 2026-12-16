"""Streaming multipart upload parsing into a managed temporary file.

Only the ``file`` part (streamed straight to disk) and optional ``title`` text
field are accepted. Nothing is buffered wholesale in memory and the declared
file-size bound is enforced while bytes arrive.
"""

from __future__ import annotations

import os
import uuid
from dataclasses import dataclass
from pathlib import Path

from python_multipart.multipart import MultipartParser, parse_options_header
from starlette.requests import Request

from takefork.service import ServiceError

MAX_TITLE_BYTES = 4096
MAX_MULTIPART_OVERHEAD = 1024 * 1024


def _limit_label(max_bytes: int) -> str:
    if max_bytes >= 1024 * 1024 * 1024:
        gib = max_bytes / (1024**3)
        return f"{gib:.0f} GiB" if abs(gib - round(gib)) < 1e-9 else f"{gib:g} GiB"
    if max_bytes >= 1024 * 1024:
        return f"{max_bytes // (1024 * 1024)} MiB"
    return f"{max_bytes} bytes"


class _UploadRejected(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


@dataclass
class ParsedUpload:
    temp_path: Path
    filename: str
    title: str | None
    file_size: int


class _UploadCollector:
    def __init__(self, upload_dir: Path, *, max_bytes: int) -> None:
        self.upload_dir = upload_dir
        self.max_bytes = max_bytes
        self.temp_path: Path | None = None
        self._fh = None
        self.filename: str | None = None
        self.title_bytes = bytearray()
        self.file_size = 0
        self.saw_file = False
        self._header_name = bytearray()
        self._header_value = bytearray()
        self._headers: dict[bytes, bytes] = {}
        self._part_kind: str | None = None
        self._title_buffer = bytearray()
        self.title: str | None = None

    # -- cleanup ---------------------------------------------------------
    def abort(self) -> None:
        try:
            if self._fh is not None:
                self._fh.close()
        finally:
            self._fh = None
            if self.temp_path is not None:
                try:
                    self.temp_path.unlink(missing_ok=True)
                except OSError:
                    pass
                self.temp_path = None

    # -- callbacks -------------------------------------------------------
    def callbacks(self) -> dict:
        return {
            "on_part_begin": self.on_part_begin,
            "on_part_data": self.on_part_data,
            "on_part_end": self.on_part_end,
            "on_header_field": self.on_header_field,
            "on_header_value": self.on_header_value,
            "on_header_end": self.on_header_end,
            "on_headers_finished": self.on_headers_finished,
            "on_end": self.on_end,
        }

    def on_part_begin(self) -> None:
        self._headers.clear()
        self._header_name.clear()
        self._header_value.clear()
        self._part_kind = None
        self._title_buffer.clear()

    def on_header_field(self, data: bytes, start: int, end: int) -> None:
        self._header_name.extend(data[start:end])

    def on_header_value(self, data: bytes, start: int, end: int) -> None:
        self._header_value.extend(data[start:end])

    def on_header_end(self) -> None:
        name = bytes(self._header_name).strip().lower()
        value = bytes(self._header_value).strip()
        if name:
            self._headers[name] = value
        self._header_name.clear()
        self._header_value.clear()

    def on_headers_finished(self) -> None:
        disposition = self._headers.get(b"content-disposition", b"")
        if not disposition:
            raise _UploadRejected(400, "invalid_input", "Malformed multipart part headers.")
        kind, params = parse_options_header(disposition)
        if kind != b"form-data":
            raise _UploadRejected(400, "invalid_input", "Malformed multipart disposition.")
        field = params.get(b"name", b"")
        field_name = field.decode("utf-8", "replace") if isinstance(field, bytes) else str(field)
        if field_name == "file":
            if self.saw_file:
                raise _UploadRejected(422, "invalid_input", "Only one video file may be uploaded.")
            raw_filename = params.get(b"filename", b"")
            if isinstance(raw_filename, bytes):
                filename = raw_filename.decode("utf-8", "replace")
            else:
                filename = str(raw_filename)
            self.filename = filename
            self.saw_file = True
            self._part_kind = "file"
            self.upload_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            self.temp_path = self.upload_dir / f"upload-{uuid.uuid4().hex}.part"
            try:
                fd = os.open(self.temp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                self._fh = os.fdopen(fd, "wb")
            except OSError as exc:
                raise _UploadRejected(500, "internal_error", "Could not store the upload.") from exc
        elif field_name == "title":
            self._part_kind = "title"
        else:
            # Unknown text fields are ignored; unknown file fields rejected.
            if b"filename" in params:
                raise _UploadRejected(422, "invalid_input", "Unexpected file field in upload.")
            self._part_kind = "ignore"

    def on_part_data(self, data: bytes, start: int, end: int) -> None:
        chunk = data[start:end]
        if self._part_kind == "file":
            self.file_size += len(chunk)
            if self.file_size > self.max_bytes:
                raise _UploadRejected(
                    413,
                    "unsupported_media",
                    f"The file exceeds the {_limit_label(self.max_bytes)} upload limit.",
                )
            if self._fh is not None:
                self._fh.write(chunk)
        elif self._part_kind == "title":
            if len(self._title_buffer) + len(chunk) > MAX_TITLE_BYTES:
                raise _UploadRejected(422, "invalid_input", "The title is too long.")
            self._title_buffer.extend(chunk)

    def on_part_end(self) -> None:
        if self._part_kind == "file":
            if self._fh is not None:
                self._fh.flush()
                self._fh.close()
                self._fh = None
        elif self._part_kind == "title":
            self.title = bytes(self._title_buffer).decode("utf-8", "replace").strip() or None
            self._title_buffer.clear()
        self._part_kind = None
        self._headers.clear()

    def on_end(self) -> None:
        pass


async def parse_upload_request(
    request: Request, *, upload_dir: Path, max_bytes: int
) -> ParsedUpload:
    """Stream a multipart/form-data upload into ``upload_dir``."""
    content_type = request.headers.get("content-type", "")
    kind, params = parse_options_header(content_type)
    if kind != b"multipart/form-data":
        raise ServiceError(
            "invalid_input", "Uploads must use multipart/form-data with a 'file' field.", 422
        )
    boundary = params.get(b"boundary")
    if not boundary or not isinstance(boundary, (bytes, str)):
        raise ServiceError("invalid_input", "Multipart boundary is missing.", 422)
    try:
        boundary_text = boundary.decode("latin-1") if isinstance(boundary, bytes) else boundary
    except Exception as exc:  # pragma: no cover - defensive
        raise ServiceError("invalid_input", "Multipart boundary is invalid.", 422) from exc

    max_body = max_bytes + MAX_MULTIPART_OVERHEAD
    declared = request.headers.get("content-length")
    if declared:
        try:
            if int(declared) > max_body:
                raise _UploadRejected(
                    413,
                    "unsupported_media",
                    f"The file exceeds the {_limit_label(max_bytes)} upload limit.",
                )
        except ValueError:
            pass

    collector = _UploadCollector(upload_dir, max_bytes=max_bytes)
    try:
        try:
            parser = MultipartParser(boundary_text, collector.callbacks())
        except Exception as exc:
            raise ServiceError("invalid_input", "Multipart boundary is invalid.", 422) from exc
        received = 0
        try:
            async for chunk in request.stream():
                received += len(chunk)
                if received > max_body:
                    raise _UploadRejected(
                        413,
                        "unsupported_media",
                        f"The file exceeds the {_limit_label(max_bytes)} upload limit.",
                    )
                if chunk:
                    parser.write(chunk)
            parser.finalize()
        except _UploadRejected:
            raise
        except ServiceError:
            raise
        except Exception as exc:
            raise _UploadRejected(
                400, "invalid_input", "The upload was malformed or interrupted."
            ) from exc
    except _UploadRejected as exc:
        collector.abort()
        raise ServiceError(exc.code, exc.message, exc.status) from exc
    except ServiceError:
        collector.abort()
        raise
    except BaseException:
        collector.abort()
        raise

    if not collector.saw_file or collector.temp_path is None or collector.filename is None:
        collector.abort()
        raise ServiceError("invalid_input", "A video file is required in the 'file' field.", 422)
    if collector._fh is not None:  # pragma: no cover - finalize should end parts
        collector._fh.close()
        collector._fh = None
    # Title may have arrived before or after the file part; last value wins.
    title = collector.title
    if title is not None and len(title) > 200:
        title = title[:200].rstrip()
    return ParsedUpload(
        temp_path=collector.temp_path,
        filename=collector.filename,
        title=title,
        file_size=collector.file_size,
    )
