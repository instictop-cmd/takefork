"""Loopback FastAPI application for TakeFork.

The app is intentionally thin: every route delegates to ``TakeForkService``.
Security (Host/Origin checks and session-token auth) is enforced by
``SecurityMiddleware``; error bodies always use ``ErrorResponse``.
"""

from __future__ import annotations

import html
import mimetypes
import re
import secrets
import time
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import quote

from fastapi import Body, FastAPI, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, HTMLResponse, Response, StreamingResponse

from takefork import __version__
from takefork.api.auth import COOKIE_NAME, SecurityMiddleware
from takefork.api.errors import error_response, register_exception_handlers
from takefork.api.upload import parse_upload_request
from takefork.core.models import (
    ExportRequest,
    JobControlRequest,
    JobCreateRequest,
    PlanRequest,
    ReviewPatchRequest,
    SampleLoadRequest,
    SetKeyRequest,
)
from takefork.service import ServiceError, TakeForkService

TERMINAL_JOB_STATUSES = frozenset({"done", "partial", "cancelled", "failed"})
COOKIE_MAX_AGE = 12 * 60 * 60

_MISSING_BUILD_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>TakeFork review UI is not built</title>
<style>
  body {{ font-family: system-ui, sans-serif; margin: 3rem auto; max-width: 40rem; padding: 0 1rem; line-height: 1.5; }}
  code {{ background: #f2f2f2; padding: 0.1rem 0.3rem; border-radius: 3px; }}
</style>
</head>
<body>
<h1>TakeFork review UI build is missing</h1>
<p>This TakeFork installation does not contain a built review interface, so there is no local UI to show.</p>
<p>From a source checkout, build it with:</p>
<pre><code>cd apps/review
npm ci
npm run build</code></pre>
<p>Then restart <code>takefork review</code>. The CLI commands and the local API are still available; see <code>takefork doctor</code>.</p>
<p>Detail: {detail}</p>
</body>
</html>
"""


def _missing_build_response(detail: str) -> HTMLResponse:
    body = _MISSING_BUILD_HTML.format(detail=html.escape(detail))
    return HTMLResponse(
        content=body,
        status_code=503,
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY",
            "Referrer-Policy": "no-referrer",
        },
    )


def _resolve_under(root: Path, relative: str) -> Path | None:
    """Resolve a relative web path safely inside ``root`` (no traversal)."""
    if not relative or "\\" in relative or "\x00" in relative or relative.startswith("/"):
        return None
    parts = PurePosixPath(relative).parts
    if not parts or any(part in ("..", ".", "") for part in parts):
        return None
    try:
        resolved_root = root.resolve()
        candidate = (root / Path(*parts)).resolve()
    except OSError:
        return None
    if not candidate.is_relative_to(resolved_root):
        return None
    if not candidate.is_file():
        return None
    return candidate


_ASSET_REF_RE = re.compile(
    r"""(?:src|href)\s*=\s*["']((?:\./|/)?assets/[^"']+)["']""", re.IGNORECASE
)
_TOKEN_META_RE = re.compile(
    r"""<meta\s+name\s*=\s*["']takefork-token["'][^>]*>\s*""", re.IGNORECASE
)


def _load_index_html(web_dir: Path) -> tuple[str | None, str | None]:
    """Load and sanity-check the built index.html; return (html, error_detail)."""
    index_path = web_dir / "index.html"
    if not index_path.is_file():
        return None, f"No index.html was found in the review web directory ({web_dir.name})."
    try:
        text = index_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None, "The review index.html could not be read as UTF-8 text."
    # Check that referenced /assets/... bundles exist so a half-copied build
    # is reported honestly rather than served as a blank page.
    for match in _ASSET_REF_RE.finditer(text):
        ref = match.group(1).split("?", 1)[0].split("#", 1)[0]
        rel = ref[2:] if ref.startswith("./") else ref.lstrip("/")
        if _resolve_under(web_dir, rel) is None:
            return None, f"A referenced UI asset is missing from the build: /{rel}"
    return text, None


def _inject_token(index_html: str, token: str) -> str:
    cleaned = _TOKEN_META_RE.sub("", index_html)
    meta = f'<meta name="takefork-token" content="{html.escape(token, quote=True)}">'
    head_open = re.search(r"<head\b[^>]*>", cleaned, flags=re.IGNORECASE)
    if head_open:
        position = head_open.end()
        return cleaned[:position] + "\n" + meta + cleaned[position:]
    head_close = re.search(r"</head\s*>", cleaned, flags=re.IGNORECASE)
    if head_close:
        return cleaned[: head_close.start()] + meta + "\n" + cleaned[head_close.start() :]
    return meta + "\n" + cleaned


def _index_response(web_dir: Path, token: str) -> Response:
    text, error_detail = _load_index_html(web_dir)
    if text is None:
        return _missing_build_response(error_detail or "The review UI build is missing.")
    body = _inject_token(text, token)
    response = HTMLResponse(
        content=body,
        status_code=200,
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY",
            "Referrer-Policy": "no-referrer",
        },
    )
    response.set_cookie(
        key=COOKIE_NAME,
        value=token,
        max_age=COOKIE_MAX_AGE,
        httponly=True,
        samesite="Strict",
        path="/",
        secure=False,
    )
    return response


def _video_content_type(path: Path) -> str:
    mapping = {
        ".mp4": "video/mp4",
        ".m4v": "video/mp4",
        ".webm": "video/webm",
        ".mov": "video/quicktime",
        ".mkv": "video/x-matroska",
    }
    return mapping.get(path.suffix.lower(), "application/octet-stream")


def _export_content_type(filename: str, kind: str) -> str:
    suffix = Path(filename).suffix.lower()
    if kind == "report" or suffix in (".md", ".markdown"):
        return "text/markdown; charset=utf-8"
    if kind == "manifest" or suffix == ".json":
        return "application/json"
    if suffix in (".mp4", ".m4v", ".webm", ".mov", ".mkv"):
        return _video_content_type(Path(filename))
    guessed, _ = mimetypes.guess_type(filename)
    return guessed or "application/octet-stream"


def _parse_range(header: str, size: int) -> tuple[int, int] | None:
    """Parse a single ``bytes=`` range; return inclusive (start, end) or None."""
    if size <= 0:
        return None
    value = header.strip()
    if not value.lower().startswith("bytes="):
        return None
    spec = value[len("bytes=") :].strip()
    if not spec or "," in spec or "-" not in spec:
        return None
    start_text, _, end_text = spec.partition("-")
    start_text = start_text.strip()
    end_text = end_text.strip()
    if start_text == "" and end_text == "":
        return None
    if start_text == "":
        if not end_text.isdigit():
            return None
        suffix_len = int(end_text)
        if suffix_len <= 0:
            return None
        start = max(0, size - suffix_len)
        end = size - 1
    else:
        if not start_text.isdigit():
            return None
        start = int(start_text)
        if start >= size:
            return None
        if end_text:
            if not end_text.isdigit():
                return None
            end = int(end_text)
            if end < start:
                return None
            end = min(end, size - 1)
        else:
            end = size - 1
    if end < start:
        return None
    return start, end


def _iter_file_range(path: Path, start: int, length: int, chunk_size: int = 64 * 1024):
    with open(path, "rb") as handle:
        handle.seek(start)
        remaining = length
        while remaining > 0:
            chunk = handle.read(min(chunk_size, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk


def _safe_ascii_filename(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", name).strip("._") or "download"
    return cleaned[:120]


def create_app(
    service: TakeForkService | None = None,
    *,
    data_dir: Path | None = None,
    sample_dir: Path | None = None,
    review_web_dir: Path | None = None,
    port: int | None = None,
    host: str = "127.0.0.1",
    session_token: str | None = None,
) -> FastAPI:
    """Create the loopback FastAPI app.

    ``port`` should be the TCP port the app is bound to so Host/Origin checks
    can pin the exact loopback authority. When omitted (embedded/test use), any
    port on 127.0.0.1/localhost is accepted.
    """
    if host not in ("127.0.0.1", "localhost"):
        raise ValueError("TakeFork only binds the local API to 127.0.0.1 or localhost")
    if port is not None and not (0 <= int(port) <= 65535):
        raise ValueError("port must be between 0 and 65535")
    if service is None:
        service = TakeForkService(
            data_dir=data_dir, sample_dir=sample_dir, review_web_dir=review_web_dir
        )
    web_dir = Path(review_web_dir) if review_web_dir is not None else Path(service.review_web_dir)
    token = session_token or secrets.token_urlsafe(32)

    app = FastAPI(
        title="TakeFork",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.service = service
    app.state.session_token = token
    app.state.web_dir = web_dir
    app.state.port = port
    app.state.host = host
    register_exception_handlers(app)
    app.add_middleware(SecurityMiddleware, token=token, port=port)

    # ------------------------------------------------------------------
    # Health
    # ------------------------------------------------------------------
    @app.get("/v1/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    # ------------------------------------------------------------------
    # Sample
    # ------------------------------------------------------------------
    @app.get("/v1/sample/info")
    def sample_info(request: Request) -> dict[str, Any]:
        return request.app.state.service.sample_info()

    @app.post("/v1/sample/load")
    def sample_load(
        request: Request, payload: SampleLoadRequest | None = Body(default=None)
    ) -> Any:
        req = payload or SampleLoadRequest()
        return request.app.state.service.load_sample(req.project_id)

    # ------------------------------------------------------------------
    # Projects
    # ------------------------------------------------------------------
    @app.get("/v1/projects")
    def list_projects(request: Request) -> Any:
        return request.app.state.service.list_projects()

    @app.post("/v1/projects", status_code=201)
    async def create_project(request: Request) -> Any:
        service: TakeForkService = request.app.state.service
        upload_dir = service.tmp_dir / "uploads"
        parsed = await parse_upload_request(
            request, upload_dir=upload_dir, max_bytes=service.max_input_bytes
        )
        try:
            with open(parsed.temp_path, "rb") as handle:
                created = await run_in_threadpool(
                    service.register_upload, parsed.filename, handle, parsed.title
                )
        finally:
            try:
                parsed.temp_path.unlink(missing_ok=True)
            except OSError:
                pass
        return created

    @app.post("/v1/projects/{project_id}/plan")
    def build_plan(project_id: str, payload: PlanRequest, request: Request) -> Any:
        return request.app.state.service.build_plan(project_id, payload)

    @app.post("/v1/projects/{project_id}/jobs", status_code=202)
    def create_job(project_id: str, payload: JobCreateRequest, request: Request) -> Any:
        return request.app.state.service.approve_and_start_job(project_id, payload.plan_hash)

    @app.post("/v1/jobs/{job_id}/control")
    def control_job(job_id: str, payload: JobControlRequest, request: Request) -> Any:
        return request.app.state.service.control_job(job_id, payload.action)

    @app.get("/v1/jobs/{job_id}/events")
    async def job_events(
        job_id: str,
        request: Request,
        after_seq: int | None = Query(default=None, ge=0),
    ) -> Response:
        service: TakeForkService = request.app.state.service
        # Surface 404 (and auth already handled) before starting the stream.
        await run_in_threadpool(service.get_job, job_id)

        cursor = int(after_seq) if after_seq is not None else 0
        last_event_id = request.headers.get("last-event-id")
        if last_event_id is not None:
            try:
                parsed_cursor = int(last_event_id.strip())
                if parsed_cursor >= 0:
                    cursor = parsed_cursor
            except ValueError:
                pass

        async def event_stream():
            nonlocal cursor
            last_write = time.monotonic()
            while True:
                if await request.is_disconnected():
                    break
                events = await run_in_threadpool(service.job_events_after, job_id, cursor)
                for event in events:
                    if event.seq <= cursor:
                        continue
                    cursor = event.seq
                    yield (
                        f"id: {event.seq}\n"
                        f"event: job\n"
                        f"data: {event.model_dump_json()}\n\n"
                    )
                    last_write = time.monotonic()
                job = await run_in_threadpool(service.get_job, job_id)
                if job.status in TERMINAL_JOB_STATUSES:
                    tail = await run_in_threadpool(service.job_events_after, job_id, cursor)
                    for event in tail:
                        if event.seq <= cursor:
                            continue
                        cursor = event.seq
                        yield (
                            f"id: {event.seq}\n"
                            f"event: job\n"
                            f"data: {event.model_dump_json()}\n\n"
                        )
                    break
                if time.monotonic() - last_write >= 10.0:
                    yield ": keep-alive\n\n"
                    last_write = time.monotonic()
                await run_in_threadpool(service.wait_for_events, job_id, cursor, 0.5)

        headers = {
            "Cache-Control": "no-cache, no-store",
            "X-Accel-Buffering": "no",
            "X-Content-Type-Options": "nosniff",
        }
        return StreamingResponse(event_stream(), media_type="text/event-stream", headers=headers)

    # ------------------------------------------------------------------
    # Review / observations
    # ------------------------------------------------------------------
    @app.get("/v1/projects/{project_id}/review")
    def get_review(project_id: str, request: Request) -> Any:
        return request.app.state.service.get_review(project_id)

    @app.patch("/v1/projects/{project_id}/review")
    def patch_review(project_id: str, payload: ReviewPatchRequest, request: Request) -> Any:
        return request.app.state.service.patch_review(project_id, payload)

    @app.get("/v1/projects/{project_id}/observations")
    def get_observations(
        project_id: str, request: Request, run_id: str | None = Query(default=None)
    ) -> Any:
        return request.app.state.service.get_observations(project_id, run_id)

    # ------------------------------------------------------------------
    # Media: source, thumbnail, frame
    # ------------------------------------------------------------------
    @app.get("/v1/projects/{project_id}/source")
    def get_source(project_id: str, request: Request) -> Response:
        service: TakeForkService = request.app.state.service
        path = service.source_media_path(project_id)
        try:
            size = path.stat().st_size
        except OSError as exc:
            raise ServiceError("not_found", "The source media is unavailable.", 404) from exc
        media_type = _video_content_type(path)
        base_headers = {
            "Accept-Ranges": "bytes",
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        }
        range_header = request.headers.get("range")
        if range_header:
            parsed_range = _parse_range(range_header, size)
            if parsed_range is None:
                return Response(
                    status_code=416,
                    headers={**base_headers, "Content-Range": f"bytes */{size}"},
                )
            start, end = parsed_range
            length = end - start + 1
            headers = {
                **base_headers,
                "Content-Type": media_type,
                "Content-Length": str(length),
                "Content-Range": f"bytes {start}-{end}/{size}",
            }
            return StreamingResponse(
                _iter_file_range(path, start, length),
                status_code=206,
                media_type=media_type,
                headers=headers,
            )
        headers = {**base_headers, "Content-Length": str(size)}
        return StreamingResponse(
            _iter_file_range(path, 0, size), media_type=media_type, headers=headers
        )

    @app.get("/v1/projects/{project_id}/thumbnail")
    def get_thumbnail(project_id: str, request: Request) -> Response:
        data = request.app.state.service.get_thumbnail_jpeg(project_id)
        return Response(
            content=data,
            media_type="image/jpeg",
            headers={
                "Cache-Control": "private, max-age=300",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @app.get("/v1/projects/{project_id}/frame")
    def get_frame(
        project_id: str,
        request: Request,
        pts_ms: int = Query(..., ge=0),
        w: int | None = Query(default=None),
    ) -> Response:
        data = request.app.state.service.get_frame_jpeg(project_id, pts_ms, w)
        return Response(
            content=data,
            media_type="image/jpeg",
            headers={
                "Cache-Control": "private, max-age=300",
                "X-Content-Type-Options": "nosniff",
            },
        )

    # ------------------------------------------------------------------
    # Exports
    # ------------------------------------------------------------------
    @app.post("/v1/projects/{project_id}/exports", status_code=201)
    def create_export(project_id: str, payload: ExportRequest, request: Request) -> Any:
        return request.app.state.service.create_export(project_id, payload)

    @app.get("/v1/exports/{export_id}/files/{index}")
    def download_export_file(export_id: str, index: int, request: Request) -> Response:
        service: TakeForkService = request.app.state.service
        path, meta = service.get_export_file(export_id, index)
        size = path.stat().st_size
        basename = PurePosixPath(meta.filename).name or "download"
        ascii_name = _safe_ascii_filename(basename)
        disposition = (
            f'attachment; filename="{ascii_name}"; '
            f"filename*=UTF-8''{quote(basename, safe='')}"
        )
        headers = {
            "Content-Disposition": disposition,
            "Content-Length": str(size),
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        }
        if meta.sha256:
            headers["ETag"] = f'"{meta.sha256}"'
        return StreamingResponse(
            _iter_file_range(path, 0, size),
            media_type=_export_content_type(meta.filename, meta.kind),
            headers=headers,
        )

    # ------------------------------------------------------------------
    # Project deletion and session key
    # ------------------------------------------------------------------
    @app.delete("/v1/projects/{project_id}")
    def delete_project(
        project_id: str, request: Request, confirm: str | None = Query(default=None)
    ) -> dict[str, Any]:
        if confirm != "true":
            raise ServiceError(
                "invalid_input",
                "Deleting a project requires the query parameter confirm=true.",
                422,
            )
        request.app.state.service.delete_project(project_id, confirm=True)
        return {"deleted": True, "id": project_id}

    @app.post("/v1/session/key")
    def set_session_key(payload: SetKeyRequest, request: Request) -> Any:
        return request.app.state.service.set_memory_key(payload.api_key)

    @app.delete("/v1/session/key")
    def clear_session_key(request: Request) -> Any:
        return request.app.state.service.clear_memory_key()

    # ------------------------------------------------------------------
    # Review UI: SPA shell, static assets, fallback
    # ------------------------------------------------------------------
    @app.get("/", include_in_schema=False)
    @app.get("/index.html", include_in_schema=False)
    def serve_index(request: Request) -> Response:
        return _index_response(request.app.state.web_dir, request.app.state.session_token)

    @app.get("/{full_path:path}", include_in_schema=False)
    def serve_static_or_spa(full_path: str, request: Request) -> Response:
        state = request.app.state
        path = full_path or ""

        if path == "v1" or path.startswith("v1/"):
            return error_response(404, "not_found", "Not found.")

        if path in ("", "index.html") or path == "p" or path.startswith("p/"):
            is_spa = path in ("", "index.html", "p") or (
                path.startswith("p/") and "/" not in path[len("p/") :] and len(path) > 2
            )
            if is_spa:
                return _index_response(state.web_dir, state.session_token)
            return error_response(404, "not_found", "Not found.")

        web_dir: Path = state.web_dir
        # Never serve raw index.html through the static path.
        if path.lower().endswith(".html") and PurePosixPath(path).name.lower() == "index.html":
            return _index_response(web_dir, state.session_token)
        resolved = _resolve_under(web_dir, path)
        if resolved is None:
            return error_response(404, "not_found", "Not found.")

        suffix = resolved.suffix.lower()
        if suffix in (".html", ".htm"):
            try:
                text = resolved.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                return _missing_build_response("An HTML asset could not be read.")
            body = _inject_token(text, state.session_token)
            return HTMLResponse(
                content=body,
                headers={
                    "Cache-Control": "no-store",
                    "X-Content-Type-Options": "nosniff",
                    "Referrer-Policy": "no-referrer",
                },
            )

        media_type, _ = mimetypes.guess_type(str(resolved))
        if suffix in (".js", ".mjs"):
            media_type = "text/javascript"
        elif suffix == ".css":
            media_type = "text/css"
        elif suffix == ".svg":
            media_type = "image/svg+xml"
        elif suffix == ".wasm":
            media_type = "application/wasm"
        elif suffix == ".webmanifest":
            media_type = "application/manifest+json"
        media_type = media_type or "application/octet-stream"
        if media_type.startswith("text/") or media_type in (
            "application/javascript",
            "application/json",
            "application/manifest+json",
            "image/svg+xml",
        ):
            if "charset=" not in media_type:
                media_type += "; charset=utf-8"

        is_hashed_asset = bool(
            path.startswith("assets/")
            and re.search(r"[-.][A-Za-z0-9_]{6,}\.[A-Za-z0-9]+$", PurePosixPath(path).name)
        )
        cache_control = (
            "private, max-age=31536000, immutable" if is_hashed_asset else "no-cache"
        )
        return FileResponse(
            path=resolved,
            media_type=media_type,
            headers={
                "Cache-Control": cache_control,
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
            },
        )

    return app
