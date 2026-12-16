from __future__ import annotations

from types import SimpleNamespace

import pytest
from cli_test_helpers import make_review

from takefork.cli import _backend
from takefork.cli._errors import CliError


def test_original_source_prefers_service_helper_not_proxy(tmp_path):
    original = tmp_path / "original.mp4"
    original.write_bytes(b"orig")

    class Service:
        def __init__(self):
            self.calls = []

        def get_original_source_path(self, project_id):
            self.calls.append(("original", project_id))
            return original

        def source_media_path(self, project_id):
            self.calls.append(("proxy", project_id))
            raise AssertionError("exports must never use the review proxy path")

    service = Service()
    assert _backend.get_original_source_path(service, "sample") == original
    assert service.calls == [("original", "sample")]


def test_original_source_falls_back_to_store_metadata_not_proxy(tmp_path):
    original = tmp_path / "stored-original.mov"
    original.write_bytes(b"orig")

    class Store:
        def get_project(self, project_id):
            return {"id": project_id, "original_path": str(original)}

    service = SimpleNamespace(store=Store())

    def forbidden_proxy(project_id):  # pragma: no cover - must not be called
        raise AssertionError("proxy path used")

    service.source_media_path = forbidden_proxy
    assert _backend.get_original_source_path(service, "trial") == original


def test_original_source_missing_helper_raises_render_exit():
    service = SimpleNamespace()
    with pytest.raises(CliError) as excinfo:
        _backend.get_original_source_path(service, "trial")
    assert excinfo.value.exit_code == 6
    assert excinfo.value.code == "render_failed"


def test_report_builder_keyword_compat_with_build_report_signature():
    seen = {}

    def build_report(task=None, success_cue=None, review=None, manifest=None, **context):
        seen.update(
            {
                "task": task,
                "success_cue": success_cue,
                "review": review,
                "manifest": manifest,
                "context": context,
            }
        )
        return "report text"

    review = make_review(project_id="sample")
    outputs = [{"file": "demo.mp4", "source": "b", "range_ms": [18000, 32000]}]
    manifest_payload = {"schema_version": 1, "outputs": []}
    result = _backend._call_report_builder(
        build_report,
        review,
        task="Join the waitlist",
        success_cue="A confirmation says I joined",
        outputs=outputs,
        manifest=manifest_payload,
        manifest_filename="manifest.json",
        include_manifest=True,
        unrelated="ignored",
    )
    assert result == "report text"
    assert seen["task"] == "Join the waitlist"
    assert seen["success_cue"] == "A confirmation says I joined"
    assert seen["review"] is review
    assert seen["manifest"] == manifest_payload
    assert seen["context"]["outputs"] == outputs
    assert seen["context"]["manifest_filename"] == "manifest.json"
    assert seen["context"]["include_manifest"] is True


def test_report_builder_explicit_params_no_var_kwargs():
    seen = {}

    def build_report(review, task, success_cue, outputs):
        seen.update(
            {
                "review": review,
                "task": task,
                "success_cue": success_cue,
                "outputs": outputs,
            }
        )
        return "ok"

    review = make_review(project_id="sample")
    outputs = [{"file": "demo.mp4"}]
    assert (
        _backend._call_report_builder(
            build_report,
            review,
            task="T",
            success_cue="S",
            outputs=outputs,
        )
        == "ok"
    )
    assert seen == {
        "review": review,
        "task": "T",
        "success_cue": "S",
        "outputs": outputs,
    }


def test_report_builder_single_review_parameter_fallback():
    def build_report(review):
        return f"only:{review.project.id}"

    review = make_review(project_id="sample")
    assert _backend._call_report_builder(build_report, review, task="T") == "only:sample"


def test_report_task_cue_reads_service_store_when_no_public_helper(tmp_path):
    class Store:
        def review_get(self, project_id):
            return {"task": "Sign up", "success_cue": "Welcome banner"}

    service = SimpleNamespace(store=Store())
    review = make_review(project_id="sample")
    assert _backend.report_task_cue(service, "sample", review) == ("Sign up", "Welcome banner")


def test_report_task_cue_prefers_public_helper_and_falls_back_to_title():
    review = make_review(project_id="sample")

    class ServiceWithHelper:
        def get_task_cue(self, project_id):
            return ("Public task", "Public cue")

    assert _backend.report_task_cue(ServiceWithHelper(), "sample", review) == (
        "Public task",
        "Public cue",
    )
    title, cue = _backend.report_task_cue(SimpleNamespace(), "sample", review)
    assert title == review.project.title
    assert cue


def test_manifest_adapter_uses_real_manifest_builder_context():
    review = make_review(project_id="sample")
    outputs = [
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
    from takefork.media.manifest import manifest_from_review

    result = _backend._call_manifest_builder(
        manifest_from_review, review, outputs=outputs
    )
    assert result.outputs[0].file == "demo.mp4"
    assert result.outputs[0].source == "b"
    assert list(result.outputs[0].range_ms) == [18000, 32000]
