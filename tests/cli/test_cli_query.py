from __future__ import annotations

import json

from takefork.cli import _backend
from takefork.cli._errors import EXIT_INVALID, EXIT_OK
from takefork.core.models import QueryMatch, QueryResponse, TimeRange


class QueryFakeService:
    def __init__(self, response=None, exc=None):
        self.response = response
        self.exc = exc
        self.calls = []
        self.other_attrs = []

    def query(self, project_id, where, *, before_ms=0, after_ms=0, run_id=None):
        self.calls.append(
            {
                "project_id": project_id,
                "where": where,
                "before_ms": before_ms,
                "after_ms": after_ms,
                "run_id": run_id,
            }
        )
        if self.exc is not None:
            raise self.exc
        if hasattr(self.response, "model_copy"):
            updates = {"before_ms": before_ms, "after_ms": after_ms, "query": where}
            if run_id is not None:
                updates["run_id"] = run_id
            return self.response.model_copy(update=updates)
        return self.response


class ServiceLikeError(Exception):
    def __init__(self, code, message, status=400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def make_response(matches=None, intervals=None, *, query="error >= 0.85", run_id="run-1"):
    matches = (
        matches
        if matches is not None
        else [
            QueryMatch(
                pts_ms=10000,
                run_id="run-1",
                scores={"error": 0.93, "waiting": 0.21, "action": 0.8},
            )
        ]
    )
    intervals = intervals if intervals is not None else [TimeRange(start_ms=5000, end_ms=13000)]
    return QueryResponse(
        project_id="sample",
        query=query,
        run_id=run_id,
        before_ms=5000,
        after_ms=3000,
        matches=matches,
        intervals=intervals,
    )


def test_query_json_stdout_is_pure_and_defaults_applied(cli, monkeypatch):
    service = QueryFakeService(
        make_response(
            matches=[QueryMatch(pts_ms=10000, run_id="run-1", scores={"error": 0.93})], intervals=[]
        )
    )
    monkeypatch.setattr(_backend, "get_service", lambda: service)
    result = cli(["query", "sample", "--where", "error >= 0.85", "--format", "json"])
    assert result.exit_code == EXIT_OK
    assert result.stderr == ""
    data = json.loads(result.stdout)
    assert data["project_id"] == "sample"
    assert data["query"] == "error >= 0.85"
    assert data["before_ms"] == 0
    assert data["after_ms"] == 0
    assert len(data["matches"]) == 1
    assert data["matches"][0]["pts_ms"] == 10000
    assert data["matches"][0]["scores"]["error"] == 0.93
    assert data["intervals"] == []
    assert service.calls == [
        {
            "project_id": "sample",
            "where": "error >= 0.85",
            "before_ms": 0,
            "after_ms": 0,
            "run_id": None,
        }
    ]


def test_query_explicit_padding_expands_intervals(cli, monkeypatch):
    service = QueryFakeService(make_response())
    monkeypatch.setattr(_backend, "get_service", lambda: service)
    result = cli(
        [
            "query",
            "sample",
            "--where",
            "error >= 0.85",
            "--before",
            "5s",
            "--after",
            "3s",
            "--format",
            "json",
        ]
    )
    assert result.exit_code == EXIT_OK
    data = json.loads(result.stdout)
    assert data["before_ms"] == 5000
    assert data["after_ms"] == 3000
    assert data["intervals"] == [{"start_ms": 5000, "end_ms": 13000}]
    assert service.calls[0]["before_ms"] == 5000
    assert service.calls[0]["after_ms"] == 3000


def test_query_custom_padding_and_run_id(cli, monkeypatch):
    service = QueryFakeService(make_response(query="waiting < 0.30", run_id="run-2"))
    monkeypatch.setattr(_backend, "get_service", lambda: service)
    result = cli(
        [
            "query",
            "sample",
            "--where",
            "waiting < 0.30",
            "--before",
            "500ms",
            "--after",
            "0",
            "--run-id",
            "run-2",
            "--format",
            "json",
        ]
    )
    assert result.exit_code == EXIT_OK
    assert service.calls[0]["before_ms"] == 500
    assert service.calls[0]["after_ms"] == 0
    assert service.calls[0]["run_id"] == "run-2"


def test_query_table_human_output(cli, monkeypatch):
    service = QueryFakeService(make_response())
    monkeypatch.setattr(_backend, "get_service", lambda: service)
    result = cli(["query", "sample", "--where", "error >= 0.85"])
    assert result.exit_code == EXIT_OK
    assert result.stderr == ""
    out = result.stdout
    assert "Project: sample" in out
    assert "Query: error >= 0.85" in out
    assert "Matches: 1" in out
    assert "00:10.000" in out
    assert "error=0.93" in out
    assert "waiting=0.21" in out
    assert "run-1" in out
    assert "00:05.000-00:13.000" in out
    assert "Intervals: 1" in out


def test_query_zero_hits_is_success_json_and_table(cli, monkeypatch):
    service = QueryFakeService(make_response(matches=[], intervals=[]))
    monkeypatch.setattr(_backend, "get_service", lambda: service)

    result = cli(["query", "sample", "--where", "error >= 0.99", "--format", "json"])
    assert result.exit_code == EXIT_OK
    data = json.loads(result.stdout)
    assert data["matches"] == []
    assert data["intervals"] == []
    assert result.stderr == ""

    result = cli(["query", "sample", "--where", "error >= 0.99"])
    assert result.exit_code == EXIT_OK
    assert "Matches: 0" in result.stdout
    assert "(no matches)" in result.stdout
    assert "Intervals: 0" in result.stdout


def test_query_invalid_durations_exit_two_without_service(cli, monkeypatch):
    service = QueryFakeService(make_response())
    monkeypatch.setattr(_backend, "get_service", lambda: service)
    for args in (
        ["query", "sample", "--where", "error >= 0.85", "--before", "nope"],
        ["query", "sample", "--where", "error >= 0.85", "--after", "-5s"],
        ["query", "sample", "--where", "error >= 0.85", "--before", "1.0005ms"],
    ):
        result = cli(args)
        assert result.exit_code == EXIT_INVALID
        assert result.stdout == ""
        assert "--before" in result.stderr or "--after" in result.stderr
        assert "Traceback" not in result.stderr
    assert service.calls == []


def test_query_invalid_format_and_empty_where_exit_two(cli, monkeypatch):
    service = QueryFakeService(make_response())
    monkeypatch.setattr(_backend, "get_service", lambda: service)
    result = cli(["query", "sample", "--where", "error >= 0.85", "--format", "xml"])
    assert result.exit_code == EXIT_INVALID
    assert "--format" in result.stderr
    result = cli(["query", "sample", "--where", "   ", "--format", "json"])
    assert result.exit_code == EXIT_INVALID
    assert "where" in result.stderr.lower()
    result = cli(["query", "sample", "--where", "error >= 0.85", "--run-id", "  "])
    assert result.exit_code == EXIT_INVALID
    assert "run-id" in result.stderr
    assert service.calls == []


def test_query_unknown_detector_error_is_clean_exit_two(cli, monkeypatch):
    service = QueryFakeService(
        exc=ServiceLikeError(
            "unknown_detector",
            "Unknown detector 'errr'. Available: action, clear, error, reset, success, task_start, waiting.",
            422,
        )
    )
    monkeypatch.setattr(_backend, "get_service", lambda: service)
    result = cli(["query", "sample", "--where", "errr >= 0.5", "--format", "json"])
    assert result.exit_code == EXIT_INVALID
    assert result.stdout == ""
    assert "Unknown detector" in result.stderr
    assert "Traceback" not in result.stderr


def test_query_malformed_expression_error_is_clean_exit_two(cli, monkeypatch):
    service = QueryFakeService(
        exc=ServiceLikeError("invalid_query", "Unexpected token at column 5.", 422)
    )
    monkeypatch.setattr(_backend, "get_service", lambda: service)
    result = cli(["query", "sample", "--where", "error >= >= 0.5"])
    assert result.exit_code == EXIT_INVALID
    assert result.stdout == ""
    assert "Unexpected token" in result.stderr
    assert "Traceback" not in result.stderr


def test_query_unscored_detector_error_is_supported_by_service_and_clean(cli, monkeypatch):
    service = QueryFakeService(
        exc=ServiceLikeError(
            "unscored_detector",
            "Detector 'confirmation_visible' has no observations in the selected run.",
            422,
        )
    )
    monkeypatch.setattr(_backend, "get_service", lambda: service)
    result = cli(["query", "sample", "--where", "confirmation_visible >= 0.85"])
    assert result.exit_code == EXIT_INVALID
    assert "confirmation_visible" in result.stderr
    assert "Traceback" not in result.stderr
    assert result.stdout == ""


def test_query_only_calls_service_query_method(cli, monkeypatch):
    class StrictFake:
        def __init__(self):
            self.queried = False

        def query(self, project_id, where, *, before_ms=0, after_ms=0, run_id=None):
            self.queried = True
            return make_response()

        def __getattr__(self, name):
            raise AssertionError(f"query must not touch service.{name}")

    service = StrictFake()
    monkeypatch.setattr(_backend, "get_service", lambda: service)
    result = cli(["query", "sample", "--where", "error >= 0.85", "--format", "json"])
    assert result.exit_code == EXIT_OK
    assert service.queried is True


def test_query_redacts_key_from_error_messages(cli, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "planted-query-secret-key")
    service = QueryFakeService(
        exc=ServiceLikeError(
            "invalid_query",
            "bad request with planted-query-secret-key inside",
            422,
        )
    )
    monkeypatch.setattr(_backend, "get_service", lambda: service)
    result = cli(["query", "sample", "--where", "error >= 0.85", "--format", "json"])
    assert result.exit_code == EXIT_INVALID
    assert "planted-query-secret-key" not in (result.stdout + result.stderr)
