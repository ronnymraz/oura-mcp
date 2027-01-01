import base64
import hashlib
import json
import stat
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import HTTPServer
from queue import Queue
from threading import Thread
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest

from oura_mcp import api, cli, server

ROTATED = {"access_token": "access-2", "refresh_token": "refresh-2", "expires_in": 3600}

TOOL_SCOPES = {
    "personal_info": "personal",
    "sleep_periods": "daily",
    "daily_sleep": "daily",
    "daily_readiness": "daily",
    "daily_activity": "daily",
    "heart_rate": "heartrate",
    "workouts": "workout",
    "sessions": "session",
    "daily_spo2": "spo2",
    "daily_stress": "stress",
    "daily_resilience": "stress",
    "vo2_max": "heart_health",
    "cardiovascular_age": "heart_health",
    "recovery_snapshot": "daily",
}


def form(request):
    assert request.url.path == "/oauth/token"
    assert request.headers["content-type"].startswith("application/x-www-form-urlencoded")
    assert "authorization" not in request.headers
    return parse_qs(request.content.decode())


@pytest.mark.parametrize("bare_code", [False, True])
def test_headless_cli(oura, monkeypatch, capsys, bare_code):
    monkeypatch.setattr(sys, "argv", ["oura-mcp", "auth", "--headless", "--port", "9123"])
    monkeypatch.setattr(cli, "HTTPServer", lambda *_: pytest.fail("Headless opened a listener"))
    query = {}

    def paste(prompt):
        if query:
            return query["state"][0]
        text = capsys.readouterr().out
        assert "test-secret" not in text
        url = urlsplit(text.splitlines()[-1])
        assert (url.scheme, url.netloc, url.path) == (
            "https",
            "cloud.ouraring.com",
            "/oauth/authorize",
        )
        query.update(parse_qs(url.query))
        if bare_code:
            return "test-code"
        return f"http://localhost:9123/callback?code=test-code&state={query['state'][0]}"

    monkeypatch.setattr(cli, "getpass", paste)
    oura.responses.append(ROTATED)
    cli.main()
    assert query["response_type"] == ["code"]
    assert query["client_id"] == ["test-app"]
    assert query["code_challenge_method"] == ["S256"]
    assert set(query["scope"][0].split()) == {
        "personal",
        "daily",
        "heartrate",
        "workout",
        "session",
        "spo2",
        "heart_health",
        "stress",
    }
    body = form(oura.requests[0])
    assert body["grant_type"] == ["authorization_code"]
    assert body["client_secret"] == ["test-secret"]
    assert body["code"] == ["test-code"]
    assert body["redirect_uri"] == query["redirect_uri"] == ["http://localhost:9123/callback"]
    digest = hashlib.sha256(body["code_verifier"][0].encode()).digest()
    assert query["code_challenge"] == [base64.urlsafe_b64encode(digest).decode().rstrip("=")]
    assert stat.S_IMODE(oura.path.stat().st_mode) == 0o600
    assert stat.S_IMODE(oura.path.parent.stat().st_mode) == 0o700
    assert set(json.loads(oura.path.read_text())) == {"access_token", "refresh_token", "expires_at"}
    output = capsys.readouterr()
    for secret in ("test-code", "test-secret", "access-2", "refresh-2", body["code_verifier"][0]):
        assert secret not in output.out + output.err


@pytest.mark.parametrize(
    "redirect",
    [
        "http://localhost:8765/callback?code=x",
        "http://localhost:8765/callback?code=x&state=wrong",
        "http://localhost:8765/callback?code=x&state=ok&state=wrong",
        "http://example.com/callback?code=x&state=ok",
        "http://localhost:8765/callback?error=access_denied&state=ok",
    ],
)
def test_invalid_redirects(redirect):
    with pytest.raises(api.ToolError):
        cli.redirect_code(redirect, "http://localhost:8765/callback", "ok")


def test_local_listener_rejects_wrong_state_then_closes(monkeypatch, capsys):
    opened, results = Queue(), Queue()

    class Local(HTTPServer):
        def server_activate(self):
            super().server_activate()
            opened.put(self.server_address)

    monkeypatch.setattr(cli, "HTTPServer", Local)
    thread = Thread(target=lambda: results.put(cli.listen(0, "test-url", "expected")), daemon=True)
    thread.start()
    address, port = opened.get(timeout=5)
    assert address == "127.0.0.1"
    with httpx2.Client(base_url=f"http://{address}:{port}", trust_env=False) as browser:
        assert browser.get("/callback?code=wrong&state=other").status_code == 400
        assert browser.get("/callback?code=secret-code&state=expected").status_code == 200
        thread.join(timeout=5)
        assert not thread.is_alive()
        assert results.get_nowait() == "secret-code"
        with pytest.raises(httpx2.ConnectError):
            browser.get("/callback")
    captured = capsys.readouterr()
    assert "secret-code" not in captured.out + captured.err


def expire(path):
    tokens = json.loads(path.read_text())
    path.write_text(json.dumps({**tokens, "expires_at": 0}))


def test_concurrent_refresh_rotates_once(authorized):
    expire(authorized.path)
    old_inode = authorized.path.stat().st_ino
    authorized.responses.append(ROTATED)
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert list(pool.map(lambda _: api.access_token(), range(4))) == ["access-2"] * 4
    assert len(authorized.requests) == 1
    body = form(authorized.requests[0])
    assert body["grant_type"] == ["refresh_token"]
    assert body["refresh_token"] == ["refresh-1"]
    assert authorized.path.stat().st_ino != old_inode
    assert stat.S_IMODE(authorized.path.stat().st_mode) == 0o600
    tokens = json.loads(authorized.path.read_text())
    assert tokens["refresh_token"] == "refresh-2"
    assert tokens["expires_at"] > time.time() + 3500
    expire(authorized.path)
    authorized.responses.append({**ROTATED, "refresh_token": "refresh-3"})
    api.access_token()
    assert form(authorized.requests[-1])["refresh_token"] == ["refresh-2"]


def test_early_401_retries_only_once(authorized):
    authorized.responses.extend([httpx2.Response(401), ROTATED, httpx2.Response(401)])
    with pytest.raises(api.ToolError, match="oura-mcp auth"):
        api.get("personal_info")
    first, refresh, retry = authorized.requests
    assert first.headers["authorization"] == "Bearer access-1"
    assert form(refresh)["refresh_token"] == ["refresh-1"]
    assert retry.headers["authorization"] == "Bearer access-2"


def test_invalid_refresh_keeps_previous_file(authorized):
    expire(authorized.path)
    before = authorized.path.read_bytes()
    authorized.responses.append(
        httpx2.Response(400, json={"error": "invalid_grant", "detail": "refresh-1"})
    )
    with pytest.raises(api.ToolError, match="Refresh token expired.*oura-mcp auth") as exc:
        api.access_token()
    assert "refresh-1" not in str(exc.value)
    assert authorized.path.read_bytes() == before


def test_missing_credentials_and_unsafe_file(authorized, monkeypatch):
    monkeypatch.delenv("OURA_CLIENT_SECRET")
    with pytest.raises(api.ToolError, match="OURA_CLIENT_SECRET"):
        cli.authorize(8765, True)
    authorized.path.chmod(0o644)
    with pytest.raises(api.ToolError, match="0600"):
        api.access_token()
    assert not authorized.requests


def test_scopes_cover_all_registered_tools():
    """Verify that the OAuth scope list covers every registered MCP tool."""
    import asyncio

    from mcp import Client

    async def get_tools():
        async with Client(server.mcp) as client:
            return [tool.name for tool in (await client.list_tools()).tools]

    registered_tools = set(asyncio.run(get_tools()))
    requested_scopes = set(cli.SCOPES.split())

    for tool in registered_tools:
        required = TOOL_SCOPES.get(tool)
        assert required is not None, f"Tool {tool!r} has no scope mapping in TOOL_SCOPES"
        assert required in requested_scopes, (
            f"Tool {tool!r} requires scope {required!r} which is missing from SCOPES"
        )
