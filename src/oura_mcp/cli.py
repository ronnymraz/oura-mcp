"""One-time OAuth authorization or MCP over stdio."""

import argparse
import base64
import hashlib
import secrets
import time
from getpass import getpass
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlencode

from mcp.server.mcpserver.exceptions import ToolError

from . import api

SCOPES = "personal daily heartrate workout session spo2 heart_health stress"


class InvalidRedirect(ToolError):
    """Unrelated request. Leave the loopback listener available for the real redirect."""


def redirect_code(url, redirect, state):
    base, _, query = url.partition("?")
    params = parse_qs(query, keep_blank_values=True)
    if base != redirect or params.get("state") != [state]:
        raise InvalidRedirect(
            "Invalid OAuth callback URL or state. Use the redirect from this attempt."
        )
    codes = params.get("code", [])
    if "error" in params or len(codes) != 1 or not codes[0]:
        raise ToolError("Oura authorization denied or missing code.")
    return codes[0]


def listen(port, url, state):
    result = None

    class Callback(BaseHTTPRequestHandler):
        timeout = 5

        def log_message(self, *args):
            pass  # The request line contains the authorization code.

        def do_GET(self):
            nonlocal result
            try:
                result = redirect_code(self.path, "/callback", state)
            except InvalidRedirect as error:
                self.send_error(400, str(error))
                return
            except ToolError as error:
                result = error
                self.send_error(400, str(error))
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(b"Code received. Return to the terminal to finish.")

    with HTTPServer(("127.0.0.1", port), Callback) as server:
        print(url, flush=True)
        deadline = time.monotonic() + 300
        while result is None:
            server.timeout = deadline - time.monotonic()
            if server.timeout <= 0:
                raise ToolError("Oura authorization timed out. Run 'oura-mcp auth' again.")
            server.handle_request()
    if isinstance(result, ToolError):
        raise result
    return result


def authorize(port, headless):
    redirect = f"http://localhost:{port}/callback"
    state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode()).digest()
    query = urlencode(
        {
            "client_id": api.credentials()["client_id"],
            "response_type": "code",
            "redirect_uri": redirect,
            "scope": SCOPES,
            "state": state,
            "code_challenge": base64.urlsafe_b64encode(digest).decode().rstrip("="),
            "code_challenge_method": "S256",
        }
    )
    url = f"https://cloud.ouraring.com/oauth/authorize?{query}"
    print("Open this URL in your browser and approve access:")
    if headless:
        print(url, flush=True)
        value = getpass("Paste the full redirected URL or code (hidden): ").strip()
        if "://" not in value:
            returned = getpass("Paste the state from that redirect (hidden): ").strip()
            value = redirect + "?" + urlencode({"code": value, "state": returned})
        code = redirect_code(value, redirect, state)
    else:
        code = listen(port, url, state)
    with api.token_file() as path:
        api.exchange(
            path,
            grant_type="authorization_code",
            code=code,
            redirect_uri=redirect,
            code_verifier=verifier,
        )
    print("Oura authorized. Tokens saved.")


def main():
    parser = argparse.ArgumentParser(description="Read Oura data over MCP stdio (default).")
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("serve", help="Run MCP over stdio")
    auth = commands.add_parser("auth", help="Authorize your Oura application once")
    auth.add_argument("--port", type=int, default=8765, help="Local redirect port (default 8765)")
    auth.add_argument("--headless", action="store_true", help="Paste redirect without a listener")
    args = parser.parse_args()
    if args.command == "auth":
        if not 1 <= args.port <= 65535:
            parser.error("Port must be between 1 and 65535.")
        try:
            authorize(args.port, args.headless)
        except ToolError as error:
            parser.exit(1, f"{error}\n")
        except OSError:
            parser.exit(1, "Cannot open the localhost callback. Try --headless or --port.\n")
        except (EOFError, KeyboardInterrupt):
            parser.exit(1, "Authorization cancelled.\n")
    else:
        from .server import mcp

        mcp.run(transport="stdio")
