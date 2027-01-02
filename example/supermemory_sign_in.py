#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""Browser sign-in for the optional supermemory adapter.

    python example/supermemory_sign_in.py           sign in
    python example/supermemory_sign_in.py logout    sign out

This is OAuth 2.1 with PKCE. Importing this module makes no network call, and
only ``login`` opens a browser. See docs/supermemory_memory_adapter.md.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import sys
import time
import webbrowser
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Callable, Iterator
from urllib.parse import parse_qsl, urlencode, urlsplit

import httpx

logger = logging.getLogger(__name__)

API_URL = "https://api.supermemory.ai"
ISSUER = f"{API_URL}/api/auth"
CALLBACK_PORT = 19885
REDIRECT_URI = f"http://127.0.0.1:{CALLBACK_PORT}/callback"
SCOPE = "openid profile email offline_access"
FOLDER = Path.home() / ".supermemory-lightagent"
SIGN_IN_AGAIN = "Run `python example/supermemory_sign_in.py` to sign in to supermemory."


class SignInError(RuntimeError):
    """Signing in failed, or the saved sign-in can no longer be used."""

    def __init__(self, message: str, *, rejected: bool = False):
        super().__init__(message)
        self.rejected = rejected


def is_signed_in() -> bool:
    """Return whether a sign-in is saved on this machine. Makes no network call."""
    return bool(_read().get("refresh_token"))


def access_token() -> str:
    """Return a current access token, renewing it when it is about to expire."""
    saved = _read()
    if _is_current(saved):
        return saved["access_token"]
    with _lock():
        saved = _read()
        if _is_current(saved):
            return saved["access_token"]
        if not saved.get("refresh_token"):
            raise SignInError(SIGN_IN_AGAIN)
        try:
            return _request_tokens(
                saved["client_id"],
                grant_type="refresh_token",
                refresh_token=saved["refresh_token"],
            )
        except SignInError as error:
            if error.rejected:
                _file().unlink(missing_ok=True)
                logger.warning("The supermemory sign-in has ended. %s", SIGN_IN_AGAIN)
            raise


def login(timeout: float = 300, open_browser: Callable[[str], Any] = webbrowser.open) -> None:
    """Sign in with the browser and save the result for this user of the machine."""
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    with _CallbackServer(state) as server:
        client_id = _read().get("client_id") or _register()
        url = f"{ISSUER}/oauth2/authorize?" + urlencode({
            "client_id": client_id,
            "redirect_uri": REDIRECT_URI,
            "response_type": "code",
            "scope": SCOPE,
            "resource": API_URL,
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "prompt": "consent",
        })
        print(f"Sign in to supermemory in your browser. If it doesn't open, visit:\n{url}", flush=True)
        open_browser(url)
        code = server.wait_for_code(timeout)
    with _lock():
        _request_tokens(
            client_id,
            grant_type="authorization_code",
            code=code,
            code_verifier=verifier,
            redirect_uri=REDIRECT_URI,
        )


def logout() -> bool:
    """End the saved sign-in here and at supermemory. Returns False if there was none."""
    with _lock():
        saved = _read()
        if saved.get("refresh_token"):
            try:
                _post("revoke", data={
                    "client_id": saved["client_id"],
                    "token": saved["refresh_token"],
                    "token_type_hint": "refresh_token",
                })
            except SignInError as error:
                if not error.rejected:
                    raise
        _file().unlink(missing_ok=True)
        return bool(saved)


class _CallbackServer(HTTPServer):
    """Wait on this machine for the browser to come back with a code."""

    def __init__(self, state: str):
        self.state = state
        self.answer: dict[str, str] | None = None
        try:
            super().__init__(("127.0.0.1", CALLBACK_PORT), _CallbackHandler)
        except OSError as error:
            raise SignInError(f"Port {CALLBACK_PORT} is in use. Finish the other sign-in first.") from error

    def wait_for_code(self, timeout: float) -> str:
        deadline = time.monotonic() + timeout
        self.timeout = 1
        while self.answer is None:
            if time.monotonic() > deadline:
                raise SignInError("Signing in took too long. Try again.")
            self.handle_request()
        if not self.answer.get("code"):
            raise SignInError("supermemory was not connected, because access was not approved.")
        return self.answer["code"]


class _CallbackHandler(BaseHTTPRequestHandler):
    timeout = 5

    def do_GET(self) -> None:
        url = urlsplit(self.path)
        answer = dict(parse_qsl(url.query))
        expected = (
            url.path == "/callback"
            and hmac.compare_digest(answer.get("state", "").encode(), self.server.state.encode())
            and answer.get("iss", ISSUER) == ISSUER
        )
        if expected:
            self.server.answer = answer
        page = b"You can close this window and return to your terminal." if expected else b"Not found"
        self.send_response(200 if expected else 404)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(page)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(page)

    def log_message(self, *args: Any) -> None:
        """Keep the sign-in code out of the terminal."""


def _register() -> str:
    return _post("register", json={
        "client_name": "supermemory for LightAgent",
        "redirect_uris": [REDIRECT_URI],
        "token_endpoint_auth_method": "none",
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "scope": SCOPE,
    })["client_id"]


def _request_tokens(client_id: str, **grant: str) -> str:
    tokens = _post("token", data={"client_id": client_id, "resource": API_URL, **grant})
    _write({
        "client_id": client_id,
        "access_token": tokens["access_token"],
        "refresh_token": tokens.get("refresh_token") or grant.get("refresh_token"),
        "expires_at": time.time() + tokens["expires_in"],
    })
    return tokens["access_token"]


def _post(endpoint: str, **body: Any) -> dict[str, Any]:
    try:
        response = httpx.post(f"{ISSUER}/oauth2/{endpoint}", timeout=10, **body)
    except httpx.HTTPError as error:
        raise SignInError(f"Could not reach supermemory to sign in: {type(error).__name__}") from error
    if response.is_success:
        return response.json() if response.content else {}
    raise SignInError(
        f"supermemory refused the sign-in request (HTTP {response.status_code}).",
        rejected=response.status_code in (400, 401),
    )


def _is_current(saved: dict[str, Any]) -> bool:
    return bool(saved.get("access_token")) and saved.get("expires_at", 0) > time.time() + 60


def _file() -> Path:
    return FOLDER / "sign-in.json"


def _read() -> dict[str, Any]:
    try:
        saved = json.loads(_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return saved if isinstance(saved, dict) else {}


def _write(saved: dict[str, Any]) -> None:
    temporary = _file().with_suffix(f".{secrets.token_hex(8)}")
    with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as file:
        json.dump(saved, file)
    os.replace(temporary, _file())


@contextmanager
def _lock() -> Iterator[None]:
    """Let one thread or process at a time change the saved sign-in."""
    FOLDER.mkdir(mode=0o700, parents=True, exist_ok=True)
    with open(FOLDER / "lock", "a+b") as file:
        if os.name == "nt":
            import msvcrt

            file.seek(0)
            msvcrt.locking(file.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                file.seek(0)
                msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(file, fcntl.LOCK_EX)
            yield


def main(command: str = "login") -> None:
    if command == "logout":
        print("Signed out." if logout() else "You were not signed in.")
    elif command == "login":
        login()
        print("Signed in. The supermemory adapter now uses this sign-in.")
    else:
        raise SystemExit("Usage: python example/supermemory_sign_in.py [login|logout]")


if __name__ == "__main__":
    try:
        main(*sys.argv[1:2])
    except SignInError as problem:
        raise SystemExit(str(problem))
