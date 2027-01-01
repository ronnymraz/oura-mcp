"""Fixed-origin Oura HTTP calls and single-use refresh token handling."""

import json
import math
import os
import tempfile
import time
from contextlib import contextmanager
from fcntl import LOCK_EX, flock
from pathlib import Path

import httpx2
from mcp.server.mcpserver.exceptions import ToolError

from . import __version__

http = httpx2.Client(
    base_url="https://api.ouraring.com",
    headers={"User-Agent": f"oura-mcp/{__version__}"},
    timeout=20,
    trust_env=False,
)
_retry_at = 0.0
REAUTH = "Run 'oura-mcp auth' to authorize."


def credentials():
    key, secret = os.getenv("OURA_CLIENT_ID"), os.getenv("OURA_CLIENT_SECRET")
    if not key or not secret:
        raise ToolError("Set OURA_CLIENT_ID and OURA_CLIENT_SECRET in the environment.")
    return {"client_id": key, "client_secret": secret}


def _request(endpoint=None, *, token=None, params=None, grant=None):
    global _retry_at
    wait = math.ceil(_retry_at - time.monotonic())
    if wait > 0:
        raise ToolError(f"Oura rate limit (429). Retry in {wait} seconds.")
    try:
        if grant is not None:
            response = http.post("/oauth/token", data={**credentials(), **grant})
        else:
            response = http.get(
                f"/v2/usercollection/{endpoint}",
                headers={"Authorization": f"Bearer {token}"},
                params=params,
            )
    except httpx2.HTTPError:
        raise ToolError("Could not reach Oura. Check the connection and try again.") from None

    status = response.status_code
    if status == 429:
        delay = response.headers.get("Retry-After", "")
        wait = int(delay) if delay.isdecimal() else 60
        _retry_at = max(_retry_at, time.monotonic() + wait)
        raise ToolError(f"Oura rate limit (429). Retry in {wait} seconds.")
    if status in (402, 403):
        raise ToolError(
            f"Oura denied access ({status}). Check active membership and granted scopes."
        )
    if grant is not None and status in (400, 401):
        if '"invalid_client"' in response.text:
            raise ToolError(
                "Oura rejected the client ID or secret. Check both environment variables."
            )
        kind = "Refresh token" if "refresh_token" in grant else "Authorization code"
        raise ToolError(f"{kind} expired or invalid. {REAUTH}")
    if status == 401:
        return None  # Refresh once, including for an early server-side expiry.
    if not response.is_success:
        raise ToolError(f"Oura request failed (HTTP {status}). Check the requested range.")
    try:
        data = response.json()
        if isinstance(data, dict):
            return data
    except ValueError:
        pass
    raise ToolError("Unexpected response from Oura.")


@contextmanager
def token_file():
    path = Path(os.getenv("OURA_TOKEN_FILE") or "~/.config/oura-mcp/tokens.json").expanduser()
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # The token inode changes on rotation. Lock a stable sibling and re-read under lock.
        with path.with_name(path.name + ".lock").open("a") as lock:
            flock(lock, LOCK_EX)
            yield path
    except OSError:
        raise ToolError(
            "Cannot access the Oura token file. Check OURA_TOKEN_FILE and permissions."
        ) from None


def exchange(path, **grant):
    data = _request(grant=grant)
    try:
        tokens = {
            "access_token": data["access_token"],
            "refresh_token": data["refresh_token"],
            "expires_at": time.time() + int(data["expires_in"]),
        }
        if not tokens["access_token"] or not tokens["refresh_token"]:
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise ToolError(f"Incomplete Oura token response. {REAUTH}") from None

    # Same filesystem, private from creation, and no partially written token file.
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as temp:
        try:
            json.dump(tokens, temp)
            temp.flush()
            os.fsync(temp.fileno())
            os.replace(temp.name, path)
        finally:
            Path(temp.name).unlink(missing_ok=True)
    return tokens["access_token"]


def access_token(rejected=None):
    with token_file() as path:
        try:
            if path.stat().st_mode & 0o077:
                raise ToolError("Oura token file is too widely accessible. Set its mode to 0600.")
            tokens = json.loads(path.read_text())
            access = tokens["access_token"]
            if access and access != rejected and tokens["expires_at"] > time.time() + 60:
                return access
            refresh = tokens["refresh_token"]
            if not refresh:
                raise ValueError
        except (FileNotFoundError, KeyError, ValueError, TypeError):
            raise ToolError(f"No usable Oura tokens. {REAUTH}") from None
        return exchange(path, grant_type="refresh_token", refresh_token=refresh)


def get(endpoint, **params):
    token = access_token()
    data = _request(endpoint, token=token, params=params)
    if data is None:
        data = _request(endpoint, token=access_token(rejected=token), params=params)
    if data is None:
        raise ToolError(f"Oura rejected the refreshed token. {REAUTH}")
    return data


def rows(endpoint, **params):
    seen = set()
    while True:
        page = get(endpoint, **params)
        if not isinstance(page.get("data"), list):
            raise ToolError("Oura returned an invalid collection.")
        yield from page["data"]
        cursor = page.get("next_token")
        if not cursor:
            return
        if not isinstance(cursor, str) or cursor in seen:
            raise ToolError("Oura returned an invalid or repeated pagination token.")
        seen.add(cursor)
        params["next_token"] = cursor
