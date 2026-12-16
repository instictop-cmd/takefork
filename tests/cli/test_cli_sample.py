from __future__ import annotations

from cli_test_helpers import make_review

from takefork.cli import _backend
from takefork.cli._errors import EXIT_INVALID, EXIT_OK, EXIT_UNAVAILABLE


class SampleFakeService:
    def __init__(self, state=None, exc=None):
        self.state = state
        self.exc = exc
        self.calls = []
        self.load_sample_calls = []

    def load_sample(self, project_id="sample"):
        self.load_sample_calls.append(project_id)
        if self.exc is not None:
            raise self.exc
        return self.state


class ServiceLikeError(Exception):
    def __init__(self, code, message, status=400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def test_sample_default_project_prints_next_steps(cli, monkeypatch):
    service = SampleFakeService(make_review(project_id="sample"))
    monkeypatch.setattr(_backend, "get_service", lambda: service)
    result = cli(["sample"])
    assert result.exit_code == EXIT_OK
    assert service.load_sample_calls == ["sample"]
    assert "offline" in result.stdout.lower()
    assert "takefork review sample" in result.stdout
    assert "takefork query sample" in result.stdout
    assert "takefork export sample" in result.stdout
    assert result.stderr == ""


def test_sample_custom_project_id(cli, monkeypatch):
    service = SampleFakeService(make_review(project_id="trial"))
    monkeypatch.setattr(_backend, "get_service", lambda: service)
    result = cli(["sample", "--project", "trial"])
    assert result.exit_code == EXIT_OK
    assert service.load_sample_calls == ["trial"]
    assert "takefork review trial" in result.stdout


def test_sample_invalid_project_id_exits_two_without_service(cli, monkeypatch):
    calls = []

    def fail_get_service():
        calls.append("called")
        raise AssertionError("service must not be constructed for invalid input")

    monkeypatch.setattr(_backend, "get_service", fail_get_service)
    result = cli(["sample", "--project", "../bad"])
    assert result.exit_code == EXIT_INVALID
    assert calls == []
    assert "Invalid project id" in result.stderr
    assert "Traceback" not in result.stderr
    assert result.stdout == ""


def test_sample_missing_assets_maps_to_exit_three(cli, monkeypatch):
    service = SampleFakeService(
        exc=ServiceLikeError("sample_unavailable", "Bundled sample is missing.", 503)
    )
    monkeypatch.setattr(_backend, "get_service", lambda: service)
    result = cli(["sample"])
    assert result.exit_code == EXIT_UNAVAILABLE
    assert "sample" in result.stderr.lower()
    assert "Traceback" not in result.stderr
    assert result.stdout == ""


def test_sample_invalid_input_maps_to_exit_two(cli, monkeypatch):
    service = SampleFakeService(
        exc=ServiceLikeError("invalid_input", "Project id is reserved.", 422)
    )
    monkeypatch.setattr(_backend, "get_service", lambda: service)
    result = cli(["sample"])
    assert result.exit_code == EXIT_INVALID
    assert "reserved" in result.stderr
    assert "Traceback" not in result.stderr


def test_sample_unexpected_error_is_clean_exit_three(cli, monkeypatch):
    service = SampleFakeService(exc=RuntimeError("disk exploded"))
    monkeypatch.setattr(_backend, "get_service", lambda: service)
    result = cli(["sample"])
    assert result.exit_code == EXIT_UNAVAILABLE
    assert "disk exploded" in result.stderr
    assert "Traceback" not in result.stderr
