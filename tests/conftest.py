"""Never use the developer's credentials, tokens, or Oura network in tests."""

import json
import time
from types import SimpleNamespace

import httpx2
import pytest

from oura_mcp import api


@pytest.fixture(autouse=True)
def oura(tmp_path, monkeypatch):
    path = tmp_path / "private" / "tokens.json"
    monkeypatch.setenv("OURA_TOKEN_FILE", str(path))
    monkeypatch.setenv("OURA_CLIENT_ID", "test-app")
    monkeypatch.setenv("OURA_CLIENT_SECRET", "test-secret")
    monkeypatch.setattr(api, "_retry_at", 0.0)
    mock = SimpleNamespace(path=path, requests=[], responses=[])

    def handle(request):
        assert request.url.host == "api.ouraring.com"
        assert request.url.scheme == "https"
        assert request.headers["User-Agent"].startswith("oura-mcp/")
        assert request.method == ("POST" if request.url.path == "/oauth/token" else "GET")
        mock.requests.append(request)
        response = mock.responses.pop(0)
        return (
            response
            if isinstance(response, httpx2.Response)
            else httpx2.Response(200, json=response)
        )

    with httpx2.Client(
        transport=httpx2.MockTransport(handle),
        base_url=api.http.base_url,
        headers=api.http.headers,
    ) as client:
        monkeypatch.setattr(api, "http", client)
        yield mock


@pytest.fixture
def authorized(oura):
    oura.path.parent.mkdir(mode=0o700)
    oura.path.write_text(
        json.dumps(
            {
                "access_token": "access-1",
                "refresh_token": "refresh-1",
                "expires_at": time.time() + 3600,
            }
        )
    )
    oura.path.chmod(0o600)
    return oura
