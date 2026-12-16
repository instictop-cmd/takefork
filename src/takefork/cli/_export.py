"""``takefork export``: local, confirmed, atomic export of reviewed outputs."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from takefork.cli import _backend, _io
from takefork.cli._errors import (
    EXIT_INVALID,
    EXIT_OK,
    EXIT_RENDER,
    EXIT_REVIEW,
    CliError,
    classify_service_error,
    clean_message,
)
from takefork.cli._validation import validate_project_id
from takefork.cli.durations import format_range

_DEMO_FILENAME = "demo.mp4"
_REPORT_FILENAME = "report.md"
_MANIFEST_FILENAME = "manifest.json"


@dataclass
class PlannedOutput:
    kind: str  # demo | evidence | report | manifest
    relpath: str
    destination: Path
    attempt_id: str | None = None
    output_id: str | None = None
    label: str | None = None
    start_ms: int | None = None
    end_ms: int | None = None


def _get(obj: Any, name: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _int_or_none(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _safe_relpath(out_dir: Path, filename: Any) -> tuple[str, Path]:
    if not isinstance(filename, str) or not filename.strip():
        raise CliError("Review state contains an output with an empty filename.", EXIT_INVALID)
    if "\x00" in filename:
        raise CliError("Review state contains an output filename with a null byte.", EXIT_INVALID)
    text = filename.strip().replace("\\", "/")
    pure = PurePosixPath(text)
    if pure.is_absolute():
        raise CliError(
            f"Refusing unsafe absolute output filename '{filename}'.", EXIT_INVALID
        )
    if not pure.parts or any(part in ("", ".", "..") for part in pure.parts):
        raise CliError(
            f"Refusing unsafe output filename '{filename}'.", EXIT_INVALID
        )
    destination = (out_dir / Path(*pure.parts)).resolve()
    try:
        destination.relative_to(out_dir)
    except ValueError:
        raise CliError(
            f"Refusing output filename that escapes --out: '{filename}'.",
            EXIT_INVALID,
        ) from None
    if destination == out_dir:
        raise CliError(
            f"Refusing output filename that resolves to --out: '{filename}'.",
            EXIT_INVALID,
        )
    return pure.as_posix(), destination


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _describe_evidence(evidence: list[PlannedOutput]) -> None:
    if not evidence:
        return
    _io.err_line("Evidence clip export warning")
    _io.err_line(
        "  Evidence clips can expose personal data (emails, passwords, "
        "notifications, private screens)."
    )
    _io.err_line(
        "  Preview these exact ranges in `takefork review` before sharing:"
    )
    for output in evidence:
        _io.err_line(
            f"  {output.relpath}  attempt {output.attempt_id or '?'}  "
            f"source {format_range({'start_ms': output.start_ms or 0, 'end_ms': output.end_ms or 0})}"
        )


def _check_collisions(
    planned: list[PlannedOutput], out_dir: Path, *, overwrite: bool
) -> None:
    collisions: list[str] = []
    bad_targets: list[str] = []
    for output in planned:
        destination = output.destination
        if os.path.lexists(destination):
            if destination.is_dir():
                bad_targets.append(f"{output.relpath} (directory)")
            else:
                collisions.append(output.relpath)
        # A parent between --out and the destination must not be a regular file.
        parent = destination.parent
        while parent != out_dir and parent.is_relative_to(out_dir):
            if parent.exists() and not parent.is_dir():
                bad_targets.append(f"{output.relpath} (parent {parent.relative_to(out_dir)} is not a directory)")
                break
            parent = parent.parent
    if bad_targets:
        raise CliError(
            "Cannot write export because destination paths conflict: "
            + ", ".join(sorted(bad_targets)),
            EXIT_INVALID,
            code="collision",
        )
    if collisions and not overwrite:
        raise CliError(
            "Refusing to overwrite existing file(s): "
            + ", ".join(collisions)
            + "\nChoose a new --out directory or pass --overwrite. Nothing was rendered.",
            EXIT_INVALID,
            code="collision",
        )


def _context_outputs(planned: list[PlannedOutput]) -> list[dict[str, Any]]:
    outputs: list[dict[str, Any]] = []
    for output in planned:
        if output.kind not in {"demo", "evidence"}:
            continue
        outputs.append(
            {
                "kind": output.kind,
                "file": output.relpath,
                "filename": output.relpath,
                "attempt_id": output.attempt_id,
                "range_ms": [output.start_ms, output.end_ms],
                "start_ms": output.start_ms,
                "end_ms": output.end_ms,
                "label": output.label,
                "id": output.output_id,
            }
        )
    return outputs


def _finalize_status(
    *,
    project_id: str,
    review: Any,
    current_revision: int,
    out_dir: Path,
    planned: list[PlannedOutput],
    records: list[dict[str, Any]],
    evidence_confirmed: bool,
    json_output: bool,
) -> int:
    files = [
        {
            "kind": record["kind"],
            "file": record["file"],
            "size_bytes": record["size_bytes"],
            "sha256": record["sha256"],
        }
        for record in records
    ]
    if json_output:
        _io.emit_json(
            {
                "project_id": project_id,
                "revision": current_revision,
                "out_dir": str(out_dir),
                "evidence_confirmed": evidence_confirmed,
                "files": files,
            }
        )
    else:
        _io.out_line(
            f"Exported {len(files)} file(s) to {out_dir} (revision {current_revision}):"
        )
        for item in files:
            _io.out_line(
                f"  {item['file']}  {item['sha256']}  {item['size_bytes']} bytes"
            )
    return EXIT_OK


def run_export(
    project_id: str,
    *,
    demo: bool = False,
    evidence: bool = False,
    report: bool = False,
    out: str | None = None,
    revision: int | None = None,
    confirm_evidence: bool = False,
    overwrite: bool = False,
    no_manifest: bool = False,
    json_output: bool = False,
) -> int:
    project_id = validate_project_id(project_id, flag="PROJECT")
    if not (demo or evidence or report):
        raise CliError(
            "Choose at least one export type: --demo, --evidence and/or --report.",
            EXIT_INVALID,
        )
    if out is None or not str(out).strip():
        raise CliError(
            "--out DIR is required (for example --out ./takefork-output).",
            EXIT_INVALID,
        )
    if revision is not None and (not isinstance(revision, int) or revision < 0):
        raise CliError("--revision must be a non-negative integer.", EXIT_INVALID)

    out_dir = Path(str(out)).expanduser().resolve()
    if out_dir.exists() and not out_dir.is_dir():
        raise CliError(
            f"--out exists but is not a directory: {out}", EXIT_INVALID
        )

    service = _backend.get_service()
    try:
        review = _backend.get_review(service, project_id, revision=revision)
    except CliError:
        raise
    except Exception as exc:
        if os.environ.get("TAKEFORK_DEBUG"):
            raise
        converted = classify_service_error(exc, default_exit=EXIT_INVALID)
        if converted is None:
            message = clean_message(str(exc)) or type(exc).__name__
            raise CliError(
                f"Could not load review state for project '{project_id}': {message}",
                EXIT_INVALID,
            ) from None
        if converted.code == "not_found" or "project" in converted.message.lower() and "not found" in converted.message.lower():
            raise CliError(
                f"Project '{project_id}' does not exist. Run `takefork sample --project sample` "
                "or analyse a recording first.",
                EXIT_INVALID,
                code="not_found",
            ) from None
        raise converted from None
    if review is None:
        raise CliError(
            f"Project '{project_id}' does not exist.", EXIT_INVALID, code="not_found"
        )

    current_revision = _int_or_none(_get(review, "revision"))
    if current_revision is None:
        current_revision = 0
    if revision is not None and current_revision != revision:
        raise CliError(
            f"Requested revision {revision} is stale; the project is at revision {current_revision}. "
            "Run `takefork review` to inspect the latest state before exporting.",
            EXIT_REVIEW,
            code="stale_revision",
            details={"current_revision": current_revision},
        )

    planned: list[PlannedOutput] = []
    evidence_planned: list[PlannedOutput] = []

    if demo:
        demo_spec = _get(review, "demo")
        if demo_spec is None or _get(demo_spec, "enabled", True) is False:
            attempts = list(_get(review, "attempts") or [])
            hint = (
                "No clean demo take is available. Review the attempts with "
                f"`takefork review {project_id}` or mark a take manually, then export again."
            )
            if attempts:
                outcomes = [
                    str(_get(item, "outcome", "unknown")) for item in attempts
                ]
                if "success" not in outcomes:
                    hint = (
                        "No clean demo take is available because no success was confirmed. "
                        f"Review the attempts with `takefork review {project_id}` or mark a take manually."
                    )
            raise CliError(hint, EXIT_REVIEW, code="no_demo")
        filename = _get(demo_spec, "filename") or _DEMO_FILENAME
        relpath, destination = _safe_relpath(out_dir, filename)
        planned.append(
            PlannedOutput(
                kind="demo",
                relpath=relpath,
                destination=destination,
                attempt_id=_get(demo_spec, "attempt_id"),
                output_id=_get(demo_spec, "id"),
                label=_get(demo_spec, "label"),
                start_ms=_int_or_none(_get(demo_spec, "start_ms")),
                end_ms=_int_or_none(_get(demo_spec, "end_ms")),
            )
        )

    if evidence:
        evidence_specs = [
            spec
            for spec in (_get(review, "evidence") or [])
            if _get(spec, "enabled", True) is not False
        ]
        if not evidence_specs:
            raise CliError(
                f"No evidence clips are available for project '{project_id}'. "
                f"Save an evidence clip in `takefork review {project_id}` first.",
                EXIT_INVALID,
                code="no_evidence",
            )
        for spec in evidence_specs:
            attempt_id = _get(spec, "attempt_id")
            filename = _get(spec, "filename") or f"evidence/attempt-{attempt_id}.mp4"
            relpath, destination = _safe_relpath(out_dir, filename)
            item = PlannedOutput(
                kind="evidence",
                relpath=relpath,
                destination=destination,
                attempt_id=attempt_id,
                output_id=_get(spec, "id"),
                label=_get(spec, "label"),
                start_ms=_int_or_none(_get(spec, "start_ms")),
                end_ms=_int_or_none(_get(spec, "end_ms")),
            )
            planned.append(item)
            evidence_planned.append(item)

    if report:
        relpath, destination = _safe_relpath(out_dir, _REPORT_FILENAME)
        planned.append(
            PlannedOutput(kind="report", relpath=relpath, destination=destination)
        )

    manifest_included = not no_manifest
    if manifest_included:
        relpath, destination = _safe_relpath(out_dir, _MANIFEST_FILENAME)
        planned.append(
            PlannedOutput(kind="manifest", relpath=relpath, destination=destination)
        )

    # Validate clip metadata before touching the filesystem.
    for output in planned:
        if output.kind in {"demo", "evidence"}:
            if output.start_ms is None or output.end_ms is None:
                raise CliError(
                    f"Review state output '{output.relpath}' is missing source range bounds.",
                    EXIT_INVALID,
                )
            if output.start_ms < 0 or output.end_ms <= output.start_ms:
                raise CliError(
                    f"Review state output '{output.relpath}' has invalid range "
                    f"[{output.start_ms}, {output.end_ms}).",
                    EXIT_INVALID,
                )

    seen_names: dict[str, str] = {}
    for output in planned:
        key = output.relpath.casefold()
        if key in seen_names:
            raise CliError(
                f"Duplicate output destination '{output.relpath}' in review state.",
                EXIT_INVALID,
            )
        seen_names[key] = output.relpath

    if evidence_planned:
        _describe_evidence(evidence_planned)

    _check_collisions(planned, out_dir, overwrite=overwrite)

    evidence_confirmed = False
    if evidence_planned:
        if confirm_evidence:
            evidence_confirmed = True
        elif _io.stdin_is_tty():
            _io.err_line(
                "Confirm that you previewed these evidence ranges and accept the privacy warning."
            )
            evidence_confirmed = _io.prompt_confirm("Export evidence clips? [y/N]: ")
            if not evidence_confirmed:
                raise CliError(
                    "Evidence export was not confirmed. Nothing was rendered.",
                    EXIT_INVALID,
                    code="approval_required",
                )
        else:
            raise CliError(
                "Evidence export requires explicit confirmation: pass --confirm-evidence "
                "after reviewing the exact ranges above. Nothing was rendered.",
                EXIT_INVALID,
                code="approval_required",
            )

    needs_source = any(output.kind in {"demo", "evidence"} for output in planned)
    source_path: Path | None = None
    if needs_source:
        try:
            source_path = Path(_backend.get_original_source_path(service, project_id))
        except CliError as exc:
            raise CliError(
                exc.message, EXIT_RENDER, code="render_failed"
            ) from None
        except Exception as exc:
            if os.environ.get("TAKEFORK_DEBUG"):
                raise
            message = clean_message(str(exc)) or type(exc).__name__
            raise CliError(
                f"Could not locate the original source for rendering: {message}",
                EXIT_RENDER,
                code="render_failed",
            ) from None
        if not source_path.is_file():
            raise CliError(
                "The original source file for this project is missing or unreadable; "
                "cannot render clips.",
                EXIT_RENDER,
                code="render_failed",
            )

    out_dir_created = not out_dir.exists()
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise CliError(
            f"Could not create output directory '{out_dir}': {exc.strerror or exc}",
            EXIT_RENDER,
            code="render_failed",
        ) from None

    stage_dir: Path | None = None
    rendered: list[dict[str, Any]] = []

    def _cleanup_stage() -> None:
        nonlocal stage_dir
        if stage_dir is not None:
            shutil.rmtree(stage_dir, ignore_errors=True)
            stage_dir = None
        if out_dir_created:
            with contextlib.suppress(OSError):
                out_dir.rmdir()

    try:
        stage_dir = Path(
            tempfile.mkdtemp(prefix=".takefork-export-", dir=str(out_dir))
        )
        clip_context = _context_outputs(planned)
        manifest_present = any(output.kind == "manifest" for output in planned)
        report_task, report_success = (
            _backend.report_task_cue(service, project_id, review)
            if any(output.kind == "report" for output in planned)
            else ("", "")
        )
        report_manifest_payload: dict[str, Any] | None = None
        manifest_content_cache: str | None = None
        if any(output.kind == "report" for output in planned) and not clip_context:
            # Report-only exports must not link clips that were not written.
            # B's manifest builder derives outputs from the review when given an
            # empty list, so pass a review copy without outputs to obtain an
            # explicit empty-output manifest for the report builder.
            manifest_review = review
            if hasattr(review, "model_copy"):
                try:
                    manifest_review = review.model_copy(
                        update={"demo": None, "evidence": []}
                    )
                except Exception:
                    manifest_review = review
            empty_manifest_json = _backend.build_manifest(
                manifest_review,
                outputs=[],
                files=[],
                exported_outputs=[],
                project_id=project_id,
                revision=current_revision,
            )
            manifest_content_cache = (
                empty_manifest_json.decode("utf-8")
                if isinstance(empty_manifest_json, bytes)
                else str(empty_manifest_json)
            )
            try:
                parsed_empty = json.loads(manifest_content_cache)
                report_manifest_payload = (
                    parsed_empty if isinstance(parsed_empty, dict) else None
                )
            except ValueError:
                report_manifest_payload = None

        for output in planned:
            staged_path = stage_dir / Path(*PurePosixPath(output.relpath).parts)
            staged_path.parent.mkdir(parents=True, exist_ok=True)
            if output.kind in {"demo", "evidence"}:
                assert source_path is not None
                _io.err_line(
                    f"Rendering {output.relpath} from source "
                    f"{format_range({'start_ms': output.start_ms or 0, 'end_ms': output.end_ms or 0})} ..."
                )
                _backend.render_export_clip(
                    source_path,
                    staged_path,
                    start_ms=int(output.start_ms or 0),
                    end_ms=int(output.end_ms or 0),
                )
                if not staged_path.is_file() or staged_path.stat().st_size <= 0:
                    raise RuntimeError(
                        f"renderer produced no output for {output.relpath}"
                    )
            elif output.kind == "report":
                _io.err_line(f"Writing {output.relpath} ...")
                report_context = {
                    "outputs": clip_context,
                    "files": clip_context,
                    "exported_outputs": clip_context,
                    "clips": clip_context,
                    "clip_outputs": clip_context,
                    "task": report_task,
                    "success_cue": report_success,
                    "cue": report_success,
                    "manifest_filename": _MANIFEST_FILENAME if manifest_present else None,
                    "include_manifest": manifest_present,
                    "evidence_confirmed": evidence_confirmed,
                    "preview_confirmed": evidence_confirmed,
                    "project_id": project_id,
                    "revision": current_revision,
                }
                if report_manifest_payload is not None:
                    report_context["manifest"] = report_manifest_payload
                report_content = _backend.build_report_markdown(
                    review, **report_context
                )
                if isinstance(report_content, bytes):
                    staged_path.write_bytes(report_content)
                else:
                    staged_path.write_text(str(report_content), encoding="utf-8")
            elif output.kind == "manifest":
                _io.err_line(f"Writing {output.relpath} ...")
                if manifest_content_cache is not None:
                    manifest_text = manifest_content_cache
                else:
                    manifest_context = {
                        "outputs": clip_context,
                        "files": clip_context,
                        "exported_outputs": clip_context,
                        "project_id": project_id,
                        "revision": current_revision,
                    }
                    manifest_review = review
                    if not clip_context and hasattr(review, "model_copy"):
                        # The portable manifest describes exactly what was exported;
                        # avoid fallback to review outputs when no clips were written.
                        try:
                            manifest_review = review.model_copy(
                                update={"demo": None, "evidence": []}
                            )
                        except Exception:
                            manifest_review = review
                    manifest_content = _backend.build_manifest(
                        manifest_review, **manifest_context
                    )
                    if isinstance(manifest_content, bytes):
                        manifest_text = manifest_content.decode("utf-8")
                    else:
                        manifest_text = str(manifest_content)
                try:
                    parsed_manifest = json.loads(manifest_text)
                except ValueError as exc:
                    raise RuntimeError(f"manifest builder returned invalid JSON: {exc}") from exc
                staged_path.write_text(
                    json.dumps(parsed_manifest, indent=2, ensure_ascii=False) + "\n",
                    encoding="utf-8",
                )
            rendered.append(
                {
                    "kind": output.kind,
                    "file": output.relpath,
                    "staged_path": staged_path,
                    "planned": output,
                }
            )

        # Compute hashes/sizes before finalization, then atomically move each file.
        pre_existing = {
            output.relpath: os.path.lexists(output.destination)
            for output in planned
        }
        for record in rendered:
            staged_path = record["staged_path"]
            record["size_bytes"] = staged_path.stat().st_size
            record["sha256"] = _sha256_file(staged_path)

        for output in planned:
            output.destination.parent.mkdir(parents=True, exist_ok=True)

        moved: list[PlannedOutput] = []
        try:
            for record in rendered:
                output = record["planned"]
                os.replace(record["staged_path"], output.destination)
                moved.append(output)
        except BaseException:
            for output in moved:
                if not pre_existing.get(output.relpath, False):
                    with contextlib.suppress(OSError):
                        output.destination.unlink()
            raise

        shutil.rmtree(stage_dir, ignore_errors=True)
        stage_dir = None
    except KeyboardInterrupt:
        _cleanup_stage()
        raise
    except CliError:
        _cleanup_stage()
        raise
    except Exception as exc:
        _cleanup_stage()
        if os.environ.get("TAKEFORK_DEBUG"):
            raise
        converted = classify_service_error(exc, default_exit=EXIT_RENDER)
        if converted is not None and converted.exit_code == EXIT_RENDER:
            message = converted.message
        else:
            message = clean_message(str(exc)) or type(exc).__name__
        raise CliError(
            "Export failed while rendering; staging files were removed and no "
            f"partial export was finalized: {message}",
            EXIT_RENDER,
            code="render_failed",
        ) from None

    records = [
        {
            "kind": record["kind"],
            "file": record["file"],
            "size_bytes": record["size_bytes"],
            "sha256": record["sha256"],
        }
        for record in rendered
    ]
    return _finalize_status(
        project_id=project_id,
        review=review,
        current_revision=current_revision,
        out_dir=out_dir,
        planned=planned,
        records=records,
        evidence_confirmed=evidence_confirmed,
        json_output=json_output,
    )
