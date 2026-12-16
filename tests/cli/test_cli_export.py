from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from cli_test_helpers import (
    make_demo_output,
    make_evidence_output,
    make_review,
)

from takefork.cli import _backend, _io
from takefork.cli._errors import (
    EXIT_INVALID,
    EXIT_OK,
    EXIT_RENDER,
    EXIT_REVIEW,
)


class ExportFakeService:
    def __init__(self, review=None, *, exc=None):
        self.review = review if review is not None else make_review(project_id="sample")
        self.exc = exc
        self.review_calls: list[str] = []
        self.load_sample_calls: list[str] = []

    def get_review(self, project_id):
        self.review_calls.append(project_id)
        if self.exc is not None:
            raise self.exc
        return self.review

    def load_sample(self, project_id="sample"):
        self.load_sample_calls.append(project_id)
        raise AssertionError("export must not load the sample fixture")


class ServiceLikeError(Exception):
    def __init__(self, code=None, message="service error", status=None):
        super().__init__(message)
        self.code = code
        self.message = message
        if status is not None:
            self.status = status


class BackendHarness:
    def __init__(self, tmp_path: Path):
        self.source_path = tmp_path / "original source ü.mp4"
        self.source_path.write_bytes(b"original-source-bytes")
        self.source_exc: Exception | None = None
        self.source_override: Path | None = None
        self.render_calls: list[dict] = []
        self.report_calls: list[dict] = []
        self.manifest_calls: list[dict] = []
        self.source_calls: list[tuple] = []
        self.render_exc: Exception | None = None
        self.render_fail_start_ms: int | None = None
        self.report_exc: Exception | None = None
        self.manifest_exc: Exception | None = None
        self.manifest_override: str | None = None
        self.render_partial_write = False

    def install(self, monkeypatch):
        monkeypatch.setattr(_backend, "get_original_source_path", self._source)
        monkeypatch.setattr(_backend, "render_export_clip", self._render)
        monkeypatch.setattr(_backend, "build_report_markdown", self._report)
        monkeypatch.setattr(_backend, "build_manifest", self._manifest)

    def _source(self, service, project_id):
        self.source_calls.append((service, project_id))
        if self.source_exc is not None:
            raise self.source_exc
        if self.source_override is not None:
            return self.source_override
        return self.source_path

    def _render(self, source_path, destination, *, start_ms, end_ms):
        self.render_calls.append(
            {
                "source_path": Path(source_path),
                "destination": Path(destination),
                "start_ms": start_ms,
                "end_ms": end_ms,
            }
        )
        if self.render_exc is not None:
            if self.render_partial_write:
                Path(destination).write_bytes(b"partial")
            raise self.render_exc
        if self.render_fail_start_ms is not None and start_ms == self.render_fail_start_ms:
            Path(destination).write_bytes(b"partial")
            raise RuntimeError(f"render failed at {start_ms}")
        data = f"RENDER:{start_ms}-{end_ms}:{Path(source_path).name}\n".encode()
        Path(destination).write_bytes(data)
        return {"size_bytes": len(data)}

    def _report(self, review, **context):
        self.report_calls.append({"review": review, **context})
        if self.report_exc is not None:
            raise self.report_exc
        lines = ["# TakeFork report", "", "Cause unknown.", ""]
        for item in context.get("outputs") or []:
            lines.append(f"[{item['file']}]({item['file']})")
        return "\n".join(lines) + "\n"

    def _manifest(self, review, **context):
        self.manifest_calls.append({"review": review, **context})
        if self.manifest_exc is not None:
            raise self.manifest_exc
        if self.manifest_override is not None:
            return self.manifest_override
        payload = {
            "schema_version": 1,
            "origin": "sample_hand_labeled",
            "duration_ms": 36000,
            "outputs": [
                {
                    "file": item["file"],
                    "source": item["attempt_id"],
                    "range_ms": item["range_ms"],
                }
                for item in context.get("outputs") or []
            ],
        }
        return json.dumps(payload, indent=2)


@pytest.fixture(autouse=True)
def harness(tmp_path, monkeypatch):
    h = BackendHarness(tmp_path)
    h.install(monkeypatch)
    return h


def use_service(monkeypatch, service):
    monkeypatch.setattr(_backend, "get_service", lambda: service)
    return service


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def export_args(*extra, project="sample", out=None):
    args = ["export", project]
    if out is not None:
        args.extend(["--out", str(out)])
    args.extend(extra)
    return args


def stage_dirs(out_dir: Path) -> list[Path]:
    if not out_dir.is_dir():
        return []
    return [p for p in out_dir.iterdir() if p.name.startswith(".takefork-export-")]


# ---------------------------------------------------------------------------
# Usage / input validation
# ---------------------------------------------------------------------------


def test_export_requires_out_and_one_output_type_without_service(
    cli, monkeypatch, tmp_path
):
    def fail():
        raise AssertionError("service must not be constructed")

    monkeypatch.setattr(_backend, "get_service", fail)
    out = tmp_path / "out"

    result = cli(export_args(out=out))
    assert result.exit_code == EXIT_INVALID
    assert "--demo" in result.stderr and "--report" in result.stderr
    assert result.stdout == ""

    result = cli(export_args("--no-manifest", out=out))
    assert result.exit_code == EXIT_INVALID
    assert "--demo" in result.stderr

    result = cli(export_args("--demo"))
    assert result.exit_code == EXIT_INVALID
    assert "--out" in result.stderr

    result = cli(export_args("--demo", out="   "))
    assert result.exit_code == EXIT_INVALID
    assert "--out" in result.stderr

    result = cli(export_args("--demo", out=out, project="../bad"))
    assert result.exit_code == EXIT_INVALID
    assert "Invalid project id" in result.stderr

    result = cli(export_args("--demo", "--revision", "-1", out=out))
    assert result.exit_code == EXIT_INVALID
    assert "--revision" in result.stderr


def test_export_out_path_is_existing_file_exits_two(cli, monkeypatch, tmp_path):
    service = use_service(monkeypatch, ExportFakeService())
    out_file = tmp_path / "notadir"
    out_file.write_text("file", encoding="utf-8")
    result = cli(export_args("--demo", out=out_file))
    assert result.exit_code == EXIT_INVALID
    assert "not a directory" in result.stderr
    assert service.review_calls == []


def test_export_missing_project_service_error_exits_two(cli, monkeypatch, tmp_path):
    use_service(
        monkeypatch,
        ExportFakeService(
            exc=ServiceLikeError("not_found", "Project not found.", 404)
        ),
    )
    out = tmp_path / "out"
    result = cli(export_args("--demo", out=out))
    assert result.exit_code == EXIT_INVALID
    assert "does not exist" in result.stderr
    assert "Traceback" not in result.stderr
    assert result.stdout == ""
    assert not out.exists()


# ---------------------------------------------------------------------------
# Demo / report / manifest basics
# ---------------------------------------------------------------------------


def test_export_demo_only_without_manifest(cli, monkeypatch, tmp_path, harness):
    service = use_service(monkeypatch, ExportFakeService())
    out = tmp_path / "out with space"
    result = cli(export_args("--demo", "--no-manifest", out=out))
    assert result.exit_code == EXIT_OK
    assert service.review_calls == ["sample"]

    demo = out / "demo.mp4"
    assert demo.is_file()
    assert demo.read_bytes() == b"RENDER:18000-32000:original source \xc3\xbc.mp4\n"
    assert not (out / "evidence").exists()
    assert not (out / "report.md").exists()
    assert not (out / "manifest.json").exists()
    assert stage_dirs(out) == []

    assert len(harness.render_calls) == 1
    call = harness.render_calls[0]
    assert call["source_path"] == harness.source_path
    assert call["start_ms"] == 18000 and call["end_ms"] == 32000
    assert call["destination"].name == "demo.mp4"
    assert call["destination"] != demo  # rendered in staging, then moved
    assert harness.source_calls == [(service, "sample")]
    assert harness.report_calls == []
    assert harness.manifest_calls == []

    assert "Exported 1 file(s)" in result.stdout
    assert "demo.mp4" in result.stdout
    assert sha256(demo) in result.stdout
    assert "Rendering demo.mp4" in result.stderr
    assert "Evidence clip export warning" not in result.stderr


def test_export_demo_auto_writes_manifest_json_mode(cli, monkeypatch, tmp_path, harness):
    use_service(monkeypatch, ExportFakeService())
    out = tmp_path / "out"
    result = cli(export_args("--demo", "--json", out=out))
    assert result.exit_code == EXIT_OK
    data = json.loads(result.stdout)
    assert result.stdout.strip().startswith("{")
    assert "Rendering demo.mp4" in result.stderr
    assert data["project_id"] == "sample"
    assert data["revision"] == 0
    assert Path(data["out_dir"]) == out.resolve()
    assert data["evidence_confirmed"] is False
    files = {item["file"]: item for item in data["files"]}
    assert set(files) == {"demo.mp4", "manifest.json"}
    assert files["demo.mp4"]["kind"] == "demo"
    assert files["demo.mp4"]["size_bytes"] == (out / "demo.mp4").stat().st_size
    assert files["demo.mp4"]["sha256"] == sha256(out / "demo.mp4")
    assert files["manifest.json"]["kind"] == "manifest"
    assert files["manifest.json"]["sha256"] == sha256(out / "manifest.json")

    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["outputs"] == [
        {"file": "demo.mp4", "source": "b", "range_ms": [18000, 32000]}
    ]
    assert not (out / "evidence").exists()
    assert not (out / "report.md").exists()
    # Only the clip context was given to the manifest builder.
    assert harness.manifest_calls[0]["outputs"] == [
        {
            "kind": "demo",
            "file": "demo.mp4",
            "filename": "demo.mp4",
            "attempt_id": "b",
            "range_ms": [18000, 32000],
            "start_ms": 18000,
            "end_ms": 32000,
            "label": "Clean demo",
            "id": "demo-b",
        }
    ]


def test_export_full_outputs_report_links_resolve_and_hashes(
    cli, monkeypatch, tmp_path, harness
):
    use_service(monkeypatch, ExportFakeService())
    out = tmp_path / "outputs"
    result = cli(
        export_args(
            "--demo", "--evidence", "--report", "--confirm-evidence", out=out
        )
    )
    assert result.exit_code == EXIT_OK
    expected = [
        "demo.mp4",
        "evidence/attempt-a.mp4",
        "report.md",
        "manifest.json",
    ]
    for rel in expected:
        assert (out / rel).is_file(), rel
    assert sorted(
        str(path.relative_to(out)) for path in out.rglob("*") if path.is_file()
    ) == sorted(expected)

    # Exact evidence range and personal-data warning on stderr.
    err = result.stderr
    assert "Evidence clip export warning" in err
    assert "personal data" in err
    assert "evidence/attempt-a.mp4" in err
    assert "[00:03.000-00:13.000)" in err
    assert "takefork review" in err

    # Render calls: demo then evidence from the original source path.
    assert [(c["start_ms"], c["end_ms"]) for c in harness.render_calls] == [
        (18000, 32000),
        (3000, 13000),
    ]
    assert all(c["source_path"] == harness.source_path for c in harness.render_calls)

    # Report context and resolving relative links.
    report_ctx = harness.report_calls[0]
    assert report_ctx["manifest_filename"] == "manifest.json"
    assert report_ctx["include_manifest"] is True
    assert report_ctx["evidence_confirmed"] is True
    assert report_ctx["project_id"] == "sample"
    assert report_ctx["revision"] == 0
    assert [item["file"] for item in report_ctx["outputs"]] == [
        "demo.mp4",
        "evidence/attempt-a.mp4",
    ]
    report_text = (out / "report.md").read_text(encoding="utf-8")
    assert "demo.mp4" in report_text
    assert "evidence/attempt-a.mp4" in report_text
    assert str(out) not in report_text
    for rel in ("demo.mp4", "evidence/attempt-a.mp4"):
        assert (out / rel).is_file()
    assert "Cause unknown." in report_text

    # Manifest built with exported outputs and reserialized as JSON.
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["outputs"] == [
        {"file": "demo.mp4", "source": "b", "range_ms": [18000, 32000]},
        {"file": "evidence/attempt-a.mp4", "source": "a", "range_ms": [3000, 13000]},
    ]

    # Human stdout lists every file with its hash.
    for rel in expected:
        assert rel in result.stdout
        assert sha256(out / rel) in result.stdout
    assert "Exported 4 file(s)" in result.stdout
    assert stage_dirs(out) == []
    assert not (out / ".takefork-export-anything").exists()


def test_export_evidence_only_auto_manifest(cli, monkeypatch, tmp_path, harness):
    use_service(monkeypatch, ExportFakeService())
    out = tmp_path / "ev"
    result = cli(
        export_args("--evidence", "--confirm-evidence", out=out)
    )
    assert result.exit_code == EXIT_OK
    assert (out / "evidence/attempt-a.mp4").is_file()
    assert (out / "manifest.json").is_file()
    assert not (out / "demo.mp4").exists()
    assert not (out / "report.md").exists()
    assert harness.report_calls == []
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["outputs"] == [
        {"file": "evidence/attempt-a.mp4", "source": "a", "range_ms": [3000, 13000]}
    ]
    assert "Evidence clip export warning" in result.stderr


def test_export_report_only_needs_no_clips_or_evidence_confirmation(
    cli, monkeypatch, tmp_path, harness
):
    use_service(monkeypatch, ExportFakeService())
    out = tmp_path / "report"
    result = cli(export_args("--report", out=out))
    assert result.exit_code == EXIT_OK
    assert (out / "report.md").is_file()
    assert (out / "manifest.json").is_file()
    assert not (out / "demo.mp4").exists()
    assert not (out / "evidence").exists()
    assert harness.render_calls == []
    assert harness.source_calls == []  # source only resolved for clips
    assert "Evidence clip export warning" not in result.stderr
    assert "personal data" not in result.stderr
    ctx = harness.report_calls[0]
    assert ctx["outputs"] == []
    assert ctx["evidence_confirmed"] is False
    assert ctx["manifest_filename"] == "manifest.json"
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["outputs"] == []
    assert harness.manifest_calls[0]["outputs"] == []


def test_export_report_no_manifest(cli, monkeypatch, tmp_path, harness):
    use_service(monkeypatch, ExportFakeService())
    out = tmp_path / "report"
    result = cli(export_args("--report", "--no-manifest", out=out))
    assert result.exit_code == EXIT_OK
    assert (out / "report.md").is_file()
    assert not (out / "manifest.json").exists()
    assert harness.report_calls[0]["manifest_filename"] is None
    assert harness.report_calls[0]["include_manifest"] is False


# ---------------------------------------------------------------------------
# Evidence confirmation rules
# ---------------------------------------------------------------------------


def test_export_evidence_non_tty_without_confirmation_exits_two(
    cli, monkeypatch, tmp_path, harness
):
    use_service(monkeypatch, ExportFakeService())
    monkeypatch.setattr(_io, "stdin_is_tty", lambda: False)
    out = tmp_path / "ev"
    result = cli(export_args("--evidence", out=out))
    assert result.exit_code == EXIT_INVALID
    assert result.stdout == ""
    assert "Evidence clip export warning" in result.stderr
    assert "personal data" in result.stderr
    assert "[00:03.000-00:13.000)" in result.stderr
    assert "--confirm-evidence" in result.stderr
    assert "Traceback" not in result.stderr
    assert harness.render_calls == []
    assert not out.exists()


def test_export_evidence_interactive_confirmation_yes(cli, monkeypatch, tmp_path, harness):
    use_service(monkeypatch, ExportFakeService())
    monkeypatch.setattr(_io, "stdin_is_tty", lambda: True)
    out = tmp_path / "ev"
    result = cli(export_args("--evidence", out=out), input="y\n")
    assert result.exit_code == EXIT_OK
    assert "Export evidence clips? [y/N]:" in result.stderr
    assert "Export evidence clips? [y/N]:" not in result.stdout
    assert (out / "evidence/attempt-a.mp4").is_file()
    assert (out / "manifest.json").is_file()


def test_export_evidence_interactive_accepts_yes(cli, monkeypatch, tmp_path):
    use_service(monkeypatch, ExportFakeService())
    monkeypatch.setattr(_io, "stdin_is_tty", lambda: True)
    out = tmp_path / "ev"
    result = cli(export_args("--evidence", out=out), input="YES\n")
    assert result.exit_code == EXIT_OK
    assert (out / "evidence/attempt-a.mp4").is_file()


@pytest.mark.parametrize("answer", ["n\n", "\n", "", "maybe\n"])
def test_export_evidence_interactive_declined_or_eof_exits_two(
    cli, monkeypatch, tmp_path, harness, answer
):
    use_service(monkeypatch, ExportFakeService())
    monkeypatch.setattr(_io, "stdin_is_tty", lambda: True)
    out = tmp_path / "ev"
    result = cli(export_args("--evidence", out=out), input=answer)
    assert result.exit_code == EXIT_INVALID
    assert result.stdout == ""
    assert "not confirmed" in result.stderr
    assert harness.render_calls == []
    assert not out.exists()


def test_export_evidence_flag_skips_prompt_even_in_tty(cli, monkeypatch, tmp_path):
    use_service(monkeypatch, ExportFakeService())
    monkeypatch.setattr(_io, "stdin_is_tty", lambda: True)
    out = tmp_path / "ev"
    result = cli(export_args("--evidence", "--confirm-evidence", out=out))
    assert result.exit_code == EXIT_OK
    assert "Export evidence clips? [y/N]:" not in result.stderr
    assert (out / "evidence/attempt-a.mp4").is_file()


def test_export_demo_only_in_tty_does_not_prompt_for_evidence(
    cli, monkeypatch, tmp_path
):
    use_service(monkeypatch, ExportFakeService())
    monkeypatch.setattr(_io, "stdin_is_tty", lambda: True)
    out = tmp_path / "demo"
    result = cli(export_args("--demo", out=out))
    assert result.exit_code == EXIT_OK
    assert "Export evidence clips?" not in result.stderr
    assert (out / "demo.mp4").is_file()


# ---------------------------------------------------------------------------
# Missing outputs and review-needed states
# ---------------------------------------------------------------------------


def test_export_demo_missing_exits_five_review_needed(cli, monkeypatch, tmp_path, harness):
    review = make_review(project_id="sample", demo=None)
    use_service(monkeypatch, ExportFakeService(review))
    out = tmp_path / "out"
    result = cli(export_args("--demo", "--report", out=out))
    assert result.exit_code == EXIT_REVIEW
    assert result.stdout == ""
    assert "No clean demo take is available" in result.stderr
    assert "takefork review sample" in result.stderr
    assert harness.render_calls == []
    assert not out.exists()


def test_export_demo_missing_only_failures_explains_no_success(
    cli, monkeypatch, tmp_path
):
    review = make_review(
        project_id="sample",
        demo=None,
        attempts=[make_attempt_error_only()],
        pairs=[],
    )
    use_service(monkeypatch, ExportFakeService(review))
    out = tmp_path / "out"
    result = cli(export_args("--demo", out=out))
    assert result.exit_code == EXIT_REVIEW
    assert "no success was confirmed" in result.stderr
    assert not out.exists()


def make_attempt_error_only():
    from cli_test_helpers import make_attempt

    return make_attempt("a", outcome="error")


def test_export_evidence_selected_with_none_exits_two(cli, monkeypatch, tmp_path, harness):
    review = make_review(project_id="sample", evidence=[])
    use_service(monkeypatch, ExportFakeService(review))
    out = tmp_path / "out"
    result = cli(export_args("--evidence", "--confirm-evidence", out=out))
    assert result.exit_code == EXIT_INVALID
    assert "No evidence clips" in result.stderr
    assert harness.render_calls == []
    assert not out.exists()

    # Report alongside evidence still refuses before rendering.
    result = cli(export_args("--evidence", "--report", "--confirm-evidence", out=out))
    assert result.exit_code == EXIT_INVALID
    assert not out.exists()


def test_export_disabled_outputs_are_absent(cli, monkeypatch, tmp_path):
    demo = make_demo_output().model_copy(update={"enabled": False})
    evidence = make_evidence_output().model_copy(update={"enabled": False})
    review = make_review(project_id="sample", demo=demo, evidence=[evidence])
    use_service(monkeypatch, ExportFakeService(review))
    out = tmp_path / "out"
    assert cli(export_args("--demo", out=out)).exit_code == EXIT_REVIEW
    assert cli(export_args("--evidence", "--confirm-evidence", out=out)).exit_code == EXIT_INVALID


# ---------------------------------------------------------------------------
# Revisions
# ---------------------------------------------------------------------------


def test_export_stale_revision_exits_five(cli, monkeypatch, tmp_path, harness):
    review = make_review(project_id="sample", revision=3)
    use_service(monkeypatch, ExportFakeService(review))
    out = tmp_path / "out"
    result = cli(export_args("--demo", "--revision", "2", out=out))
    assert result.exit_code == EXIT_REVIEW
    assert "stale" in result.stderr.lower()
    assert "revision 3" in result.stderr
    assert harness.render_calls == []
    assert not out.exists()

    result = cli(export_args("--demo", "--revision", "3", out=out))
    assert result.exit_code == EXIT_OK
    assert (out / "demo.mp4").is_file()


def test_export_supports_explicit_revision_history_service(cli, monkeypatch, tmp_path):
    class RevisionService:
        def __init__(self):
            self.calls = []

        def get_review(self, project_id):
            self.calls.append(("current", project_id))
            return make_review(project_id=project_id, revision=5)

        def get_review_at_revision(self, project_id, revision):
            self.calls.append(("historical", project_id, revision))
            return make_review(project_id=project_id, revision=revision)

    service = use_service(monkeypatch, RevisionService())
    out = tmp_path / "out"
    result = cli(export_args("--demo", "--revision", "2", "--json", out=out))
    assert result.exit_code == EXIT_OK
    data = json.loads(result.stdout)
    assert data["revision"] == 2
    assert service.calls == [("historical", "sample", 2)]
    assert (out / "demo.mp4").is_file()


# ---------------------------------------------------------------------------
# Overwrite / collision protection
# ---------------------------------------------------------------------------


def test_export_refuses_collision_and_renders_nothing(cli, monkeypatch, tmp_path, harness):
    use_service(monkeypatch, ExportFakeService())
    out = tmp_path / "out"
    (out / "evidence").mkdir(parents=True)
    existing = out / "evidence/attempt-a.mp4"
    existing.write_bytes(b"existing-evidence")
    result = cli(export_args("--evidence", "--confirm-evidence", out=out))
    assert result.exit_code == EXIT_INVALID
    assert result.stdout == ""
    assert "Refusing to overwrite" in result.stderr
    assert "evidence/attempt-a.mp4" in result.stderr
    assert existing.read_bytes() == b"existing-evidence"
    assert not (out / "manifest.json").exists()
    assert harness.render_calls == []
    assert stage_dirs(out) == []


def test_export_collision_on_manifest_only_blocks_unless_no_manifest_or_overwrite(
    cli, monkeypatch, tmp_path, harness
):
    use_service(monkeypatch, ExportFakeService())
    out = tmp_path / "out"
    out.mkdir()
    manifest = out / "manifest.json"
    manifest.write_text('{"old": true}\n', encoding="utf-8")

    result = cli(export_args("--demo", out=out))
    assert result.exit_code == EXIT_INVALID
    assert "manifest.json" in result.stderr
    assert not (out / "demo.mp4").exists()
    assert manifest.read_text(encoding="utf-8") == '{"old": true}\n'
    assert harness.render_calls == []

    # --no-manifest removes it from planned destinations and succeeds.
    result = cli(export_args("--demo", "--no-manifest", out=out))
    assert result.exit_code == EXIT_OK
    assert (out / "demo.mp4").is_file()
    assert manifest.read_text(encoding="utf-8") == '{"old": true}\n'

    # --overwrite replaces existing planned files (including manifest).
    (out / "demo.mp4").write_bytes(b"old-demo")
    result = cli(export_args("--demo", "--overwrite", out=out))
    assert result.exit_code == EXIT_OK
    assert (out / "demo.mp4").read_bytes() != b"old-demo"
    assert json.loads(manifest.read_text(encoding="utf-8"))["outputs"][0]["file"] == "demo.mp4"


def test_export_overwrite_full_replaces_all_planned_files(cli, monkeypatch, tmp_path):
    use_service(monkeypatch, ExportFakeService())
    out = tmp_path / "out"
    (out / "evidence").mkdir(parents=True)
    (out / "demo.mp4").write_bytes(b"old demo")
    (out / "evidence/attempt-a.mp4").write_bytes(b"old evidence")
    (out / "report.md").write_text("old report", encoding="utf-8")
    (out / "manifest.json").write_text("old manifest", encoding="utf-8")
    result = cli(
        export_args(
            "--demo",
            "--evidence",
            "--report",
            "--confirm-evidence",
            "--overwrite",
            out=out,
        )
    )
    assert result.exit_code == EXIT_OK
    assert (out / "demo.mp4").read_bytes().startswith(b"RENDER:18000-32000:")
    assert (out / "evidence/attempt-a.mp4").read_bytes().startswith(b"RENDER:3000-13000:")
    assert "old report" not in (out / "report.md").read_text(encoding="utf-8")
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert len(manifest["outputs"]) == 2
    assert stage_dirs(out) == []


def test_export_destination_directory_or_parent_file_conflict_exits_two(
    cli, monkeypatch, tmp_path, harness
):
    use_service(monkeypatch, ExportFakeService())
    out = tmp_path / "out"
    (out / "demo.mp4").mkdir(parents=True)
    result = cli(export_args("--demo", "--no-manifest", out=out))
    assert result.exit_code == EXIT_INVALID
    assert "demo.mp4" in result.stderr
    assert "directory" in result.stderr
    assert harness.render_calls == []

    out2 = tmp_path / "out2"
    out2.mkdir()
    (out2 / "evidence").write_text("i am a file", encoding="utf-8")
    result = cli(export_args("--evidence", "--confirm-evidence", out=out2))
    assert result.exit_code == EXIT_INVALID
    assert "evidence/attempt-a.mp4" in result.stderr
    assert harness.render_calls == []


# ---------------------------------------------------------------------------
# Unsafe filenames and duplicates
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad_name", ["../escape.mp4", "/tmp/escape.mp4", "evidence/../../escape.mp4"])
def test_export_rejects_unsafe_filenames(cli, monkeypatch, tmp_path, harness, bad_name):
    review = make_review(
        project_id="sample",
        demo=make_demo_output().model_copy(update={"filename": bad_name}),
    )
    use_service(monkeypatch, ExportFakeService(review))
    out = tmp_path / "out"
    result = cli(export_args("--demo", out=out))
    assert result.exit_code == EXIT_INVALID
    assert result.stdout == ""
    assert "unsafe" in result.stderr.lower() or "escapes" in result.stderr.lower()
    assert not (tmp_path / "escape.mp4").exists()
    assert harness.render_calls == []


def test_export_rejects_duplicate_destinations(cli, monkeypatch, tmp_path, harness):
    ev1 = make_evidence_output("a", filename="evidence/same.mp4")
    ev2 = make_evidence_output("b", start_ms=18000, end_ms=32000, filename="evidence/same.mp4")
    review = make_review(project_id="sample", evidence=[ev1, ev2])
    use_service(monkeypatch, ExportFakeService(review))
    out = tmp_path / "out"
    result = cli(
        export_args("--evidence", "--confirm-evidence", out=out)
    )
    assert result.exit_code == EXIT_INVALID
    assert "Duplicate" in result.stderr
    assert harness.render_calls == []
    assert not out.exists()


def test_export_rejects_invalid_review_range(cli, monkeypatch, tmp_path, harness):
    review = make_review(project_id="sample")
    review.demo.start_ms = 20000
    review.demo.end_ms = 10000
    use_service(monkeypatch, ExportFakeService(review))
    out = tmp_path / "out"
    result = cli(export_args("--demo", out=out))
    assert result.exit_code == EXIT_INVALID
    assert "invalid range" in result.stderr.lower()
    assert harness.render_calls == []
    assert not out.exists()


# ---------------------------------------------------------------------------
# Render failures, cleanup and exit 6
# ---------------------------------------------------------------------------


def test_export_render_failure_cleans_stage_and_exits_six(
    cli, monkeypatch, tmp_path, harness
):
    harness.render_exc = RuntimeError("ffmpeg exploded")
    use_service(monkeypatch, ExportFakeService())
    out = tmp_path / "out"
    result = cli(export_args("--demo", "--report", out=out))
    assert result.exit_code == EXIT_RENDER
    assert result.stdout == ""
    assert "Export failed while rendering" in result.stderr
    assert "ffmpeg exploded" in result.stderr
    assert "Traceback" not in result.stderr
    assert not (out / "demo.mp4").exists()
    assert not (out / "report.md").exists()
    assert not (out / "manifest.json").exists()
    assert stage_dirs(out) == []
    assert harness.report_calls == [] and harness.manifest_calls == []


def test_export_second_clip_failure_leaves_no_finalized_files(
    cli, monkeypatch, tmp_path, harness
):
    harness.render_fail_start_ms = 3000
    use_service(monkeypatch, ExportFakeService())
    out = tmp_path / "out"
    result = cli(
        export_args("--demo", "--evidence", "--report", "--confirm-evidence", out=out)
    )
    assert result.exit_code == EXIT_RENDER
    assert not out.exists() or list(out.iterdir()) == []
    assert len(harness.render_calls) == 2
    assert stage_dirs(out) == []


def test_export_report_builder_failure_cleans_stage_and_preserves_existing_overwrite(
    cli, monkeypatch, tmp_path, harness
):
    harness.report_exc = RuntimeError("report template exploded")
    use_service(monkeypatch, ExportFakeService())
    out = tmp_path / "out"
    result = cli(export_args("--demo", "--report", out=out))
    assert result.exit_code == EXIT_RENDER
    assert "report template exploded" in result.stderr
    assert not out.exists() or list(out.iterdir()) == []

    # With --overwrite and an existing file, a later failure leaves it untouched.
    out2 = tmp_path / "out2"
    out2.mkdir()
    existing = out2 / "demo.mp4"
    existing.write_bytes(b"existing-demo")
    result = cli(
        export_args("--demo", "--report", "--overwrite", out=out2)
    )
    assert result.exit_code == EXIT_RENDER
    assert existing.read_bytes() == b"existing-demo"
    assert not (out2 / "manifest.json").exists()
    assert stage_dirs(out2) == []


def test_export_invalid_manifest_json_exits_six_and_cleans(
    cli, monkeypatch, tmp_path, harness
):
    harness.manifest_override = "not json"
    use_service(monkeypatch, ExportFakeService())
    out = tmp_path / "out"
    result = cli(export_args("--demo", out=out))
    assert result.exit_code == EXIT_RENDER
    assert "invalid JSON" in result.stderr
    assert not out.exists() or list(out.iterdir()) == []
    assert stage_dirs(out) == []


def test_export_missing_original_source_exits_six_before_rendering(
    cli, monkeypatch, tmp_path, harness
):
    harness.source_override = tmp_path / "does-not-exist.mp4"
    use_service(monkeypatch, ExportFakeService())
    out = tmp_path / "out"
    result = cli(export_args("--demo", out=out))
    assert result.exit_code == EXIT_RENDER
    assert "original source" in result.stderr.lower()
    assert harness.render_calls == []
    assert not out.exists()

    harness.source_exc = RuntimeError("no stored original path")
    result = cli(export_args("--demo", out=out))
    assert result.exit_code == EXIT_RENDER
    assert "Could not locate the original source" in result.stderr
    assert "no stored original path" in result.stderr
    assert harness.render_calls == []
    assert not out.exists()


def test_export_error_messages_redact_api_key(cli, monkeypatch, tmp_path, harness):
    monkeypatch.setenv("GEMINI_API_KEY", "planted-export-secret-key")
    harness.render_exc = RuntimeError("render failed with planted-export-secret-key")
    use_service(monkeypatch, ExportFakeService())
    out = tmp_path / "out"
    result = cli(export_args("--demo", out=out))
    assert result.exit_code == EXIT_RENDER
    assert "planted-export-secret-key" not in (result.stdout + result.stderr)
    assert "[redacted]" in result.stderr
