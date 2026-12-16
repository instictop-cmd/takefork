"""Loopback API security, session auth, UI shell and error-shape tests."""

from __future__ import annotations

import json
from pathlib import Path

from _util import make_web_dir

from takefork.api.server import create_app
from takefork.service import TakeForkService


def test_health_is_unauthenticated_and_minimal(harness):
    c = harness.client
    response = c.get("/v1/health", headers={"X-TakeFork-Token": ""})
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": "0.1.0"}
    assert set(response.json()) == {"status", "version"}


def test_host_and_origin_validation(harness):
    c = harness.client
    h = harness.headers
    base = harness.base_url
    # Wrong host name / wrong port / malformed host
    assert c.get("/v1/health", headers={"host": "evil.example"}).status_code == 403
    assert c.get("/v1/health", headers={"host": f"127.0.0.1:{harness.port + 1}"}).status_code == 403
    assert c.get("/v1/health", headers={"host": "127.0.0.1"}).status_code == 403
    assert c.get("/v1/health", headers={"host": "127.0.0.1:notaport"}).status_code == 403
    # Allowed hosts
    assert c.get("/v1/health", headers={"host": f"127.0.0.1:{harness.port}"}).status_code == 200
    assert c.get("/v1/health", headers={"host": f"localhost:{harness.port}"}).status_code == 200
    # Cross-origin rejected even with a valid token
    evil = c.get("/v1/projects", headers={**h, "origin": "http://evil.example"})
    assert evil.status_code == 403
    assert evil.json()["error"]["code"] == "forbidden"
    other_port = c.get(
        "/v1/projects", headers={**h, "origin": f"http://127.0.0.1:{harness.port + 1}"}
    )
    assert other_port.status_code == 403
    assert c.get("/v1/projects", headers={**h, "origin": "null"}).status_code == 403
    assert c.get("/v1/projects", headers={**h, "origin": "https://127.0.0.1:8765"}).status_code == 403
    # Same-origin localhost/127.0.0.1 accepted
    ok = c.get(
        "/v1/projects",
        headers={**h, "origin": f"http://localhost:{harness.port}"},
    )
    assert ok.status_code == 200
    assert "access-control-allow-origin" not in {k.lower() for k in ok.headers}
    # Mutating cross-origin also rejected before auth
    post = c.post(
        "/v1/session/key",
        json={"api_key": "test-key-12345678"},
        headers={"origin": "http://evil.example", **h},
    )
    assert post.status_code == 403
    # Host validation applies to the SPA shell too
    assert c.get("/", headers={"host": "evil.example"}).status_code == 403


def test_token_auth_cookie_and_header_flows(harness):
    c = harness.client
    h = harness.headers
    # Fresh client without the SPA cookie
    from fastapi.testclient import TestClient

    raw = TestClient(harness.app, base_url=harness.base_url)
    try:
        missing = raw.get("/v1/projects")
        assert missing.status_code == 401
        assert missing.json()["error"]["code"] == "unauthorized"
        wrong = raw.get("/v1/projects", headers={"X-TakeFork-Token": "wrong-token"})
        assert wrong.status_code == 401
        bad_cookie = raw.get("/v1/projects", headers={"cookie": "takefork_session=wrong"})
        assert bad_cookie.status_code == 401
        # Header token works for GET without a cookie
        assert raw.get("/v1/projects", headers=h).status_code == 200
        # Cookie alone suffices for GET (media/API)
        raw.get("/")
        assert raw.get("/v1/projects").status_code == 200
        # Mutating request with cookie but no header is rejected (CSRF guard)
        cookie_only = raw.post("/v1/sample/load", json={})
        assert cookie_only.status_code == 401
        wrong_header = raw.post(
            "/v1/sample/load", json={}, headers={"X-TakeFork-Token": "nope"}
        )
        assert wrong_header.status_code == 401
        # Mutating request with a matching header works even without cookie
        no_cookie = TestClient(harness.app, base_url=harness.base_url)
        try:
            ok = no_cookie.post("/v1/session/key", json={"api_key": "test-key-12345678"}, headers=h)
            assert ok.status_code == 200
            cleared = no_cookie.delete("/v1/session/key", headers=h)
            assert cleared.status_code == 200
        finally:
            no_cookie.close()
    finally:
        raw.close()


def test_ui_index_injects_token_and_sets_strict_cookie(harness):
    c = harness.client
    # Use a fresh client so we can inspect the Set-Cookie header directly.
    from fastapi.testclient import TestClient

    fresh = TestClient(harness.app, base_url=harness.base_url)
    try:
        response = fresh.get("/")
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/html")
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["x-frame-options"] == "DENY"
        set_cookie = response.headers.get("set-cookie", "")
        assert "takefork_session=" in set_cookie
        assert "HttpOnly" in set_cookie
        assert "SameSite=Strict" in set_cookie
        assert "Path=/" in set_cookie
        assert f'<meta name="takefork-token" content="{harness.token}">' in response.text
        # Token appears only in the meta tag/cookie, never in the URL.
        assert harness.token not in str(response.url)
        assert str(response.url).endswith("/")
        # SPA fallback for /p/{id}
        spa = fresh.get("/p/some-project-id")
        assert spa.status_code == 200
        assert f'<meta name="takefork-token" content="{harness.token}">' in spa.text
        assert "takefork_session=" in spa.headers.get("set-cookie", "")
        # index.html served with injected token, never the raw built file
        raw_index = fresh.get("/index.html")
        assert raw_index.status_code == 200
        assert "takefork-token" in raw_index.text
        assert (harness.web_dir / "index.html").read_text() != raw_index.text
    finally:
        fresh.close()


def test_static_assets_require_cookie_and_are_cached(harness):
    from fastapi.testclient import TestClient

    fresh = TestClient(harness.app, base_url=harness.base_url)
    try:
        assert fresh.get("/assets/index-abc12345.js").status_code == 401
        assert (
            fresh.get("/assets/index-abc12345.js", headers=harness.headers).status_code == 200
        )
        # Loading the shell sets the cookie for <script>/<img>/<video> requests
        assert fresh.get("/").status_code == 200
        js = fresh.get("/assets/index-abc12345.js")
        assert js.status_code == 200
        assert js.headers["content-type"].startswith("text/javascript")
        assert "immutable" in js.headers["cache-control"]
        css = fresh.get("/assets/index-abc12345.css")
        assert css.status_code == 200
        assert css.headers["content-type"].startswith("text/css")
        favicon = fresh.get("/favicon.svg")
        assert favicon.status_code == 200
        assert favicon.headers["content-type"].startswith("image/svg+xml")
        # Traversal / unknown paths are rejected without reading outside the dist dir.
        # Dot segments normalized to /index.html may serve the token-injected shell,
        # but never raw file contents or anything outside the dist directory.
        for path in (
            "/assets/does-not-exist.js",
            "/assets/..%2F..%2Fetc%2Fpasswd",
            "/assets/%2e%2e%2f%2e%2e%2fetc%2fpasswd",
            "/../etc/passwd",
            "/etc/passwd",
        ):
            response = fresh.get(path)
            assert response.status_code in (404, 422)
            assert "root:" not in response.text
        normalized = fresh.get("/assets/%2e%2e/index.html")
        if normalized.status_code == 200:
            assert "takefork-token" in normalized.text
            assert (harness.web_dir / "index.html").read_text() != normalized.text
        # API unknown path returns JSON 404, not the SPA shell
        unknown = fresh.get("/v1/does-not-exist")
        assert unknown.status_code == 404
        assert unknown.json()["error"]["code"] == "not_found"
    finally:
        fresh.close()


def test_missing_build_returns_clear_503(tmp_path, harness_factory, service_factory):
    svc = service_factory()
    empty = tmp_path / "empty-web"
    empty.mkdir()
    h = harness_factory(svc, web=empty)
    response = h.client.get("/")
    assert response.status_code == 503
    assert "text/html" in response.headers["content-type"]
    assert "build" in response.text.lower()
    assert "takefork-token" not in response.text
    assert h.client.get("/p/abc").status_code == 503
    assert h.client.get("/assets/index-abc12345.js").status_code == 401


def test_incomplete_build_missing_asset_returns_503(tmp_path, harness_factory, service_factory):
    web = make_web_dir(tmp_path / "partial", include_assets=False)
    svc = service_factory()
    h = harness_factory(svc, web=web)
    response = h.client.get("/")
    assert response.status_code == 503
    assert "missing" in response.text.lower()


def test_app_generates_fresh_random_session_tokens(tmp_path, service_factory):
    svc = service_factory()
    app_a = create_app(svc, port=9001)
    app_b = create_app(svc, port=9002)
    token_a = app_a.state.session_token
    token_b = app_b.state.session_token
    assert token_a != token_b
    assert len(token_a) >= 40  # token_urlsafe(32) -> 43 chars


def test_session_key_endpoints_never_return_or_echo_key(harness, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    c = harness.client
    h = harness.headers
    key = "super-secret-test-key-987654"
    # Cookie-only mutation is rejected
    assert c.post("/v1/session/key", json={"api_key": key}).status_code == 401
    response = c.post("/v1/session/key", json={"api_key": key}, headers=h)
    assert response.status_code == 200
    status = response.json()
    assert status["available"] is True
    assert status["source"] == "memory"
    assert status["env_var"] == "GEMINI_API_KEY"
    assert key not in response.text
    # key_status via service returns metadata only
    assert key not in json.dumps(harness.service.key_status().model_dump())
    assert harness.service.key_status().source == "memory"
    assert key not in repr(harness.service)
    # Environment fallback after clearing memory
    monkeypatch.setenv("GEMINI_API_KEY", "env-secret-key-123456789")
    harness.service.clear_memory_key()
    env_status = c.delete("/v1/session/key", headers=h)
    assert env_status.status_code == 200
    assert env_status.json()["source"] == "environment"
    assert "env-secret-key-123456789" not in env_status.text
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    cleared = c.delete("/v1/session/key", headers=h)
    assert cleared.status_code == 200
    assert cleared.json()["available"] is False
    assert cleared.json()["source"] is None
    # Invalid key is rejected without echoing the submitted value
    bad = c.post("/v1/session/key", json={"api_key": "tiny"}, headers=h)
    assert bad.status_code == 422
    assert bad.json()["error"]["code"] == "invalid_input"
    assert "tiny" not in bad.text
    bad2 = c.post("/v1/session/key", json={"api_key": "short"}, headers=h)
    assert bad2.status_code == 422
    assert "short" not in bad2.text
    short_ok = c.post("/v1/session/key", json={"api_key": "12345678"}, headers=h)
    assert short_ok.status_code == 200
    assert c.delete("/v1/session/key", headers=h).json()["available"] is False
    too_long = c.post("/v1/session/key", json={"api_key": "k" * 500}, headers=h)
    assert too_long.status_code == 422
    assert "k" * 50 not in too_long.text


def test_error_responses_use_contract_shape(harness):
    c = harness.client
    h = harness.headers
    not_found = c.get("/v1/projects/does-not-exist/review", headers=h)
    assert not_found.status_code == 404
    body = not_found.json()
    assert set(body) == {"error"}
    assert body["error"]["code"] == "not_found"
    assert isinstance(body["error"]["message"], str) and body["error"]["message"]
    # Malformed JSON body
    malformed = c.post(
        "/v1/sample/load",
        content=b"{not json",
        headers={**h, "content-type": "application/json"},
    )
    assert malformed.status_code == 422
    assert malformed.json()["error"]["code"] == "invalid_input"
    # Schema validation error, not a stack trace
    invalid = c.post(
        "/v1/projects/does-not-exist/plan",
        json={"task": "", "success_cue": "x"},
        headers=h,
    )
    assert invalid.status_code == 422
    assert invalid.json()["error"]["code"] == "invalid_input"
    # Method not allowed
    method = c.put("/v1/health")
    assert method.status_code == 405
    assert method.json()["error"]["code"] == "method_not_allowed"
    # CORS preflight gets no CORS approval
    preflight = c.options(
        "/v1/projects",
        headers={
            "origin": "http://evil.example",
            "access-control-request-method": "POST",
        },
    )
    assert preflight.status_code == 403
    assert "access-control-allow-origin" not in {k.lower() for k in preflight.headers}
