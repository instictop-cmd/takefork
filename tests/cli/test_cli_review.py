from __future__ import annotations

from cli_test_helpers import make_project, project_list

from takefork.cli import _backend, _review
from takefork.cli._errors import EXIT_INVALID, EXIT_OK, EXIT_UNAVAILABLE


class ReviewFakeService:
    def __init__(self, projects=()):
        self.projects = list(projects)
        self.calls = []
        self.load_sample_calls = []

    def list_projects(self):
        self.calls.append(("list_projects",))
        return project_list(*self.projects)

    def get_project(self, project_id):
        self.calls.append(("get_project", project_id))
        for project in self.projects:
            if project.id == project_id:
                return project
        raise FileNotFoundError(project_id)

    def load_sample(self, project_id="sample"):
        self.load_sample_calls.append(project_id)
        raise AssertionError("review must not pre-seed the sample implicitly")


def install_fake_server(monkeypatch, *, port=None, browser_calls=None, error=None):
    calls = []

    def fake_run_server(service, *, port, on_ready):
        calls.append({"service": service, "port": port})
        if error is not None:
            raise error
        actual = port if port else 43210
        on_ready(f"http://127.0.0.1:{actual}/")

    monkeypatch.setattr(_review, "_run_server", fake_run_server)
    if browser_calls is not None:
        monkeypatch.setattr(
            _review.webbrowser,
            "open",
            lambda url: browser_calls.append(url) or True,
        )
    return calls


def test_review_project_no_open_prints_url_and_no_browser(cli, monkeypatch):
    service = ReviewFakeService([make_project("sample")])
    monkeypatch.setattr(_backend, "get_service", lambda: service)
    browsers = []
    calls = install_fake_server(monkeypatch, browser_calls=browsers)
    result = cli(["review", "sample", "--no-open"])
    assert result.exit_code == EXIT_OK
    assert "http://127.0.0.1:43210/p/sample" in result.stdout
    assert "127.0.0.1" in result.stderr
    assert "Ctrl-C" in result.stderr
    assert browsers == []
    assert calls[0]["port"] == 0
    assert calls[0]["service"] is service
    assert service.load_sample_calls == []
    assert "?" not in result.stdout
    assert "#" not in result.stdout
    assert "token" not in result.stdout.lower()


def test_review_project_option_port_and_browser(cli, monkeypatch):
    service = ReviewFakeService([make_project("sample")])
    monkeypatch.setattr(_backend, "get_service", lambda: service)
    browsers = []
    calls = install_fake_server(monkeypatch, browser_calls=browsers)
    result = cli(["review", "--project", "sample", "--port", "4501"])
    assert result.exit_code == EXIT_OK
    assert result.stdout.strip() == "http://127.0.0.1:4501/p/sample"
    assert browsers == ["http://127.0.0.1:4501/p/sample"]
    assert calls[0]["port"] == 4501


def test_review_no_project_opens_start_page(cli, monkeypatch):
    service = ReviewFakeService([])
    monkeypatch.setattr(_backend, "get_service", lambda: service)
    browsers = []
    calls = install_fake_server(monkeypatch, browser_calls=browsers)
    result = cli(["review"])
    assert result.exit_code == EXIT_OK
    assert result.stdout.strip() == "http://127.0.0.1:43210/"
    assert browsers == ["http://127.0.0.1:43210/"]
    assert calls and calls[0]["port"] == 0
    assert service.calls == []


def test_review_both_project_forms_same_id(cli, monkeypatch):
    service = ReviewFakeService([make_project("sample")])
    monkeypatch.setattr(_backend, "get_service", lambda: service)
    install_fake_server(monkeypatch)
    result = cli(["review", "sample", "--project", "sample", "--no-open"])
    assert result.exit_code == EXIT_OK
    assert "/p/sample" in result.stdout


def test_review_conflicting_project_forms_exit_two(cli, monkeypatch):
    service = ReviewFakeService([make_project("sample")])
    monkeypatch.setattr(_backend, "get_service", lambda: service)
    calls = install_fake_server(monkeypatch)
    result = cli(["review", "sample", "--project", "other"])
    assert result.exit_code == EXIT_INVALID
    assert "Conflicting" in result.stderr
    assert calls == []


def test_review_missing_project_clear_error_exit_two(cli, monkeypatch):
    service = ReviewFakeService([])
    monkeypatch.setattr(_backend, "get_service", lambda: service)
    calls = install_fake_server(monkeypatch)
    result = cli(["review", "sample", "--no-open"])
    assert result.exit_code == EXIT_INVALID
    assert "does not exist" in result.stderr
    assert "takefork sample" in result.stderr
    assert calls == []
    assert result.stdout == ""
    assert service.load_sample_calls == []


def test_review_missing_other_project_does_not_auto_load_sample(cli, monkeypatch):
    service = ReviewFakeService([make_project("sample")])
    monkeypatch.setattr(_backend, "get_service", lambda: service)
    calls = install_fake_server(monkeypatch)
    result = cli(["review", "trial", "--no-open"])
    assert result.exit_code == EXIT_INVALID
    assert "does not exist" in result.stderr
    assert calls == []
    assert service.load_sample_calls == []


def test_review_invalid_project_id_and_port(cli, monkeypatch):
    service = ReviewFakeService([])
    monkeypatch.setattr(_backend, "get_service", lambda: service)
    calls = install_fake_server(monkeypatch)

    result = cli(["review", "../etc", "--no-open"])
    assert result.exit_code == EXIT_INVALID
    assert "Invalid project id" in result.stderr

    result = cli(["review", "", "--no-open"])
    assert result.exit_code == EXIT_INVALID
    assert "must not be empty" in result.stderr

    result = cli(["review", "sample", "--port", "70000"])
    assert result.exit_code == EXIT_INVALID
    assert calls == []

    result = cli(["review", "sample", "--port", "notanint"])
    assert result.exit_code == EXIT_INVALID
    assert calls == []


def test_review_server_errors_map_cleanly(cli, monkeypatch):
    service = ReviewFakeService([make_project("sample")])
    monkeypatch.setattr(_backend, "get_service", lambda: service)

    install_fake_server(monkeypatch, error=OSError("Address already in use"))
    result = cli(["review", "sample", "--no-open"])
    assert result.exit_code == EXIT_INVALID
    assert "Could not start" in result.stderr
    assert "Traceback" not in result.stderr

    install_fake_server(monkeypatch, error=ImportError("no uvicorn"))
    result = cli(["review", "sample", "--no-open"])
    assert result.exit_code == EXIT_UNAVAILABLE
    assert "unavailable" in result.stderr.lower()
    assert "Traceback" not in result.stderr

    install_fake_server(monkeypatch, error=KeyboardInterrupt())
    result = cli(["review", "sample", "--no-open"])
    assert result.exit_code == EXIT_OK
    assert "stopped" in result.stderr.lower()

    install_fake_server(monkeypatch, error=RuntimeError("boom"))
    result = cli(["review", "sample", "--no-open"])
    assert result.exit_code == EXIT_UNAVAILABLE
    assert "boom" in result.stderr
    assert "Traceback" not in result.stderr


def test_review_browser_open_failure_is_warning_not_failure(cli, monkeypatch):
    service = ReviewFakeService([make_project("sample")])
    monkeypatch.setattr(_backend, "get_service", lambda: service)
    install_fake_server(monkeypatch, browser_calls=[])

    def boom(url):
        raise RuntimeError("no display")

    monkeypatch.setattr(_review.webbrowser, "open", boom)
    result = cli(["review", "sample"])
    assert result.exit_code == EXIT_OK
    assert "http://127.0.0.1:43210/p/sample" in result.stdout
    assert "could not open a browser" in result.stderr.lower()


def test_review_list_projects_error_is_clean(cli, monkeypatch):
    class BrokenService:
        def list_projects(self):
            raise RuntimeError("db corrupt")

    monkeypatch.setattr(_backend, "get_service", lambda: BrokenService())
    calls = install_fake_server(monkeypatch)
    result = cli(["review", "sample", "--no-open"])
    assert result.exit_code in {EXIT_INVALID, EXIT_UNAVAILABLE}
    assert "db corrupt" in result.stderr
    assert "Traceback" not in result.stderr
    assert calls == []
