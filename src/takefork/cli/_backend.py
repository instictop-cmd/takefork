"""Single wiring seam between the CLI and service/API/media modules.

Other modules are written concurrently; keeping every cross-package call here
(and importing lazily) makes final integration a localized change and lets
CLI tests substitute fakes.
"""

from __future__ import annotations

import importlib
import inspect
from pathlib import Path
from typing import Any

from takefork.cli._errors import EXIT_INVALID, CliError, is_not_found_error


def _get(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


# ---------------------------------------------------------------------------
# Service facade (Agent E: takefork.service.TakeForkService)
# ---------------------------------------------------------------------------


def get_service(data_dir: Path | None = None):
    """Construct the shared ``TakeForkService`` facade."""
    module = importlib.import_module("takefork.service")
    service_cls = module.TakeForkService
    if data_dir is None:
        return service_cls()
    try:
        return service_cls(data_dir=data_dir)
    except TypeError:
        return service_cls()


def list_projects(service) -> list[Any]:
    listing = service.list_projects()
    items = _get(listing, "projects", listing)
    return list(items or [])


def project_exists(service, project_id: str) -> bool:
    lister = getattr(service, "list_projects", None)
    if callable(lister):
        for project in list_projects(service):
            ident = _get(project, "id")
            if ident == project_id:
                return True
        return False
    getter = getattr(service, "get_project", None)
    if callable(getter):
        try:
            getter(project_id)
            return True
        except Exception as exc:
            if is_not_found_error(exc):
                return False
            raise
    return False


def ensure_key_status(service) -> Any:
    """Return key status if the service exposes it; never return key material."""
    getter = getattr(service, "key_status", None)
    if not callable(getter):
        return None
    return getter()


def extract_project_id(created: Any) -> str | None:
    project = _get(created, "project")
    if project is not None:
        ident = _get(project, "id")
        if ident:
            return str(ident)
    ident = _get(created, "project_id") or _get(created, "id")
    return str(ident) if ident else None


# ---------------------------------------------------------------------------
# Review state / revisions
# ---------------------------------------------------------------------------


def get_review(service, project_id: str, *, revision: int | None = None):
    """Fetch the review state, optionally at a specific revision if supported."""
    if revision is None:
        state = service.get_review(project_id)
        return _check_requested_revision(state, revision)
    # Look for an explicit revision-aware API on the service or store.
    for method_name in ("get_review_at_revision", "review_at_revision"):
        method = getattr(service, method_name, None)
        if callable(method):
            try:
                state = method(project_id, revision)
            except TypeError:
                state = method(project_id, revision=revision)
            return state
    get_review_method = getattr(service, "get_review", None)
    if callable(get_review_method):
        try:
            params = inspect.signature(get_review_method).parameters
        except (TypeError, ValueError):
            params = {}
        if "revision" in params:
            state = get_review_method(project_id, revision=revision)
            return _check_requested_revision(state, revision)
        state = get_review_method(project_id)
        current = _get(state, "revision")
        if current is not None and int(current) != int(revision):
            raise CliError(
                f"Requested revision {revision} is stale; the project is at revision {current}.",
                5,
                code="stale_revision",
                details={"current_revision": current},
            )
        return state
    raise CliError("Service does not expose get_review().", EXIT_INVALID)


def _check_requested_revision(state: Any, revision: int | None) -> Any:
    if revision is not None:
        current = _get(state, "revision")
        if current is not None and int(current) != int(revision):
            raise CliError(
                f"Requested revision {revision} is stale; the project is at revision {current}.",
                5,
                code="stale_revision",
                details={"current_revision": current},
            )
    return state


def get_original_source_path(service, project_id: str) -> Path:
    """Resolve the trusted original source file used for exports.

    Preferred helper is ``service.get_original_source_path(project_id)`` (per
    lead integration note). Falls back to store metadata if absent; never uses
    the browser playback proxy.
    """
    for method_name in ("get_original_source_path", "original_source_path"):
        method = getattr(service, method_name, None)
        if callable(method):
            result = method(project_id)
            if callable(result):
                result = result()
            return Path(result)
    # Fallback: ask the store/repository for the project's stored original path.
    store = (
        getattr(service, "store", None)
        or getattr(service, "repository", None)
        or getattr(service, "repo", None)
    )
    if store is not None:
        for method_name in ("get_original_source_path", "original_source_path", "get_source_path"):
            method = getattr(store, method_name, None)
            if callable(method):
                result = method(project_id)
                return Path(result)
        project = None
        getter = getattr(store, "get_project", None)
        if callable(getter):
            try:
                project = getter(project_id)
            except Exception:
                project = None
        if project is not None:
            for attr in ("original_path", "source_path", "local_source_path", "source_file"):
                value = _get(project, attr)
                if value:
                    return Path(value)
    raise CliError(
        f"Could not locate the original source file for project '{project_id}'.",
        6,
        code="render_failed",
    )


def report_task_cue(service, project_id: str, review: Any) -> tuple[str, str]:
    """Best-effort retrieval of the stored task and success cue for reports.

    Prefers a public service helper; otherwise reads the persisted project /
    review document fields (read-only) and finally falls back to the project
    title so a report can still be generated.
    """
    for method_name in ("get_report_task_cue", "report_task_cue", "get_task_cue"):
        method = getattr(service, method_name, None)
        if callable(method):
            try:
                result = method(project_id)
            except TypeError:
                try:
                    result = method(project_id, review)
                except Exception:
                    result = None
            except Exception:
                result = None
            if isinstance(result, (tuple, list)) and len(result) == 2:
                return str(result[0]), str(result[1])
            if isinstance(result, dict):
                task = result.get("task")
                cue = result.get("success_cue") or result.get("cue")
                if task and cue:
                    return str(task), str(cue)
    store = getattr(service, "store", None)
    if store is not None:
        for getter_name, keys in (
            ("review_get", ("task", "success_cue")),
            ("run_latest", ("task", "success_cue")),
            ("project_get", ("task", "success_cue")),
        ):
            getter = getattr(store, getter_name, None)
            if not callable(getter):
                continue
            try:
                record = getter(project_id)
            except Exception:
                record = None
            if isinstance(record, dict):
                task = record.get(keys[0])
                cue = record.get(keys[1])
                if task and cue:
                    return str(task), str(cue)
    project = _get(review, "project")
    title = _get(project, "title") or "Recorded task"
    return str(title), "Visible success confirmation"


# ---------------------------------------------------------------------------
# Review API app (Agent E: takefork.api.server)
# ---------------------------------------------------------------------------


def build_review_app(service):
    module = importlib.import_module("takefork.api.server")
    create_app = module.create_app
    return create_app(service)


# ---------------------------------------------------------------------------
# Media builders (Agent B: takefork.media) - filled in by export wiring
# ---------------------------------------------------------------------------


def _find_callable(module_names: tuple[str, ...], names: tuple[str, ...]):
    for module_name in module_names:
        try:
            module = importlib.import_module(module_name)
        except ImportError:
            continue
        for name in names:
            candidate = getattr(module, name, None)
            if callable(candidate):
                return candidate
    return None


def render_export_clip(
    source_path: Path,
    destination: Path,
    *,
    start_ms: int,
    end_ms: int,
) -> Any:
    """Render one silent, frame-accurate MP4 from the original source file."""
    renderer = _find_callable(
        ("takefork.media.export", "takefork.media"),
        ("render_clip", "render_export_clip", "render_output"),
    )
    if renderer is None:
        raise RuntimeError("takefork.media has no clip renderer (render_clip)")
    return _call_renderer(renderer, source_path, destination, start_ms=start_ms, end_ms=end_ms)


def _call_renderer(renderer, source_path: Path, destination: Path, *, start_ms: int, end_ms: int):
    try:
        params = inspect.signature(renderer).parameters
    except (TypeError, ValueError):
        params = {}
    names = set(params)
    has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    kwargs: dict[str, Any] = {}

    # Preferred keyword-based invocation.
    mapping = {
        "original": source_path,
        "source": source_path,
        "source_path": source_path,
        "original_path": source_path,
        "input_path": source_path,
        "input": source_path,
        "src": source_path,
        "destination": destination,
        "output_path": destination,
        "output": destination,
        "dest": destination,
        "out_path": destination,
        "target": destination,
        "start_ms": start_ms,
        "end_ms": end_ms,
    }
    if names or has_var_kw:
        unused = dict(mapping)
        for name in names:
            if name in mapping:
                kwargs[name] = mapping[name]
                unused.pop(name, None)
        if kwargs:
            return renderer(**kwargs)
    return renderer(source_path, start_ms, end_ms, destination)


def build_report_markdown(review: Any, **context: Any) -> str:
    """Build deterministic report Markdown using Agent B's report builder."""
    builder = _find_callable(
        ("takefork.media.report", "takefork.media.export", "takefork.media"),
        (
            "build_report",
            "build_report_markdown",
            "render_report",
            "render_report_markdown",
            "report_markdown",
        ),
    )
    if builder is None:
        raise RuntimeError("takefork.media has no report builder (build_report)")
    return _call_report_builder(builder, review, **context)


def _call_report_builder(builder, review: Any, **context: Any) -> str:
    try:
        params = inspect.signature(builder).parameters
    except (TypeError, ValueError):
        params = {}
    names = set(params)
    has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    has_review_param = bool(names & {"review", "state", "review_state"})
    kwargs: dict[str, Any] = {}
    for name in names:
        if name in {"review", "state", "review_state"}:
            kwargs[name] = review
        elif name in context:
            kwargs[name] = context[name]
    if has_var_kw:
        for key, value in context.items():
            if key not in names:
                kwargs[key] = value
        # Keyword-style builders such as build_report(task, success_cue, review,
        # manifest, **context) must not receive ``review`` positionally too.
        if kwargs and (has_review_param or any(name in context for name in names)):
            return builder(**kwargs)
        return builder(review, **context)
    if kwargs:
        try:
            return builder(**kwargs)
        except TypeError:
            pass
    return builder(review)


def build_manifest(review: Any, **context: Any) -> str:
    """Serialize the portable manifest using Agent B/core helpers."""
    candidates = []
    for mod_name in (
        "takefork.media.report",
        "takefork.media.manifest",
        "takefork.media.export",
        "takefork.media",
    ):
        try:
            module = importlib.import_module(mod_name)
        except ImportError:
            continue
        for name in (
            "manifest_from_review",
            "build_manifest",
            "build_portable_manifest",
            "portable_manifest",
            "render_manifest",
            "manifest_json",
        ):
            builder = getattr(module, name, None)
            if callable(builder):
                candidates.append(builder)
    for builder in candidates:
        try:
            result = _call_manifest_builder(builder, review, **context)
        except TypeError:
            continue
        if isinstance(result, str):
            return result
        if result is not None:
            import json

            if hasattr(result, "model_dump"):
                result = result.model_dump(mode="json")
            return json.dumps(result, indent=2, ensure_ascii=False) + "\n"
    raise RuntimeError("no manifest builder found in takefork.media")


def _call_manifest_builder(builder, review: Any, **context: Any) -> Any:
    try:
        params = inspect.signature(builder).parameters
    except (TypeError, ValueError):
        params = {}
    names = set(params)
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return builder(review, **context)
    kwargs = {}
    for name in names:
        if name in {"review", "state", "review_state"}:
            kwargs[name] = review
        elif name in context:
            kwargs[name] = context[name]
    if kwargs:
        return builder(**kwargs)
    return builder(review)


def verify_rendered_clip(path: Path) -> Any:
    """Probe a rendered output if media.probe exposes a helper."""
    probe_mod = None
    for mod_name in ("takefork.media.probe", "takefork.media.export", "takefork.media"):
        try:
            probe_mod = importlib.import_module(mod_name)
            break
        except ImportError:
            continue
    if probe_mod is not None:
        for name in ("probe_media", "probe_video", "probe", "probe_clip"):
            func = getattr(probe_mod, name, None)
            if callable(func):
                try:
                    return func(path)
                except Exception:
                    return None
    return None
