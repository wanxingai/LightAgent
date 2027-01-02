import base64
import hashlib
import importlib.util
import os
import socket
import stat
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import urlopen

import httpx
import pytest


class FakeSupermemoryOAuth:
    """Answer like supermemory's sign-in server, and refuse what it would refuse."""

    def __init__(self):
        self.calls = []
        self.challenge = None
        self.refresh_token = None
        self.issued = 0
        self.offline = False

    def post(self, url, timeout, json=None, data=None):
        endpoint = url.removeprefix("https://api.supermemory.ai/api/auth/oauth2/")
        self.calls.append((endpoint, json or data))
        if self.offline:
            raise httpx.ConnectError("no network")
        status, body = getattr(self, endpoint)(json or data)
        return httpx.Response(status, json=body)

    def register(self, body):
        assert body["token_endpoint_auth_method"] == "none"
        return 201, {"client_id": "app"}

    def token(self, body):
        assert body["client_id"] == "app"
        assert body["resource"] == "https://api.supermemory.ai"
        if body["grant_type"] == "authorization_code":
            challenge = base64.urlsafe_b64encode(hashlib.sha256(body["code_verifier"].encode()).digest())
            if body["code"] != "code" or challenge.rstrip(b"=").decode() != self.challenge:
                return 400, {"error": "invalid_grant"}
        elif body["refresh_token"] != self.refresh_token:
            return 400, {"error": "invalid_grant"}
        self.issued += 1
        self.refresh_token = f"refresh-{self.issued}"
        return 200, {"access_token": f"access-{self.issued}", "refresh_token": self.refresh_token, "expires_in": 3600}

    def revoke(self, body):
        known = body["token"] == self.refresh_token
        self.refresh_token = None
        return (200, {}) if known else (400, {"error": "invalid_request"})

    def browser(self, *answers):
        """Return a browser that sends each answer to the page it was told to come back to."""
        def open_page(url):
            request = {key: values[0] for key, values in parse_qs(urlsplit(url).query).items()}
            assert request["code_challenge_method"] == "S256"
            self.challenge = request["code_challenge"]

            def visit():
                for answer in answers:
                    try:
                        urlopen(f"{request['redirect_uri']}?{urlencode({'state': request['state'], **answer})}").read()
                    except OSError:
                        pass

            threading.Thread(target=visit, daemon=True).start()

        return open_page


@pytest.fixture
def server(monkeypatch):
    server = FakeSupermemoryOAuth()
    monkeypatch.setattr(httpx, "post", server.post)
    return server


@pytest.fixture
def sign_in(server, tmp_path):
    path = Path(__file__).resolve().parents[1] / "example" / "supermemory_sign_in.py"
    spec = importlib.util.spec_from_file_location("supermemory_sign_in_example", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.FOLDER = tmp_path / "sign-in"
    with socket.create_server(("127.0.0.1", 0)) as free:
        module.CALLBACK_PORT = free.getsockname()[1]
    module.REDIRECT_URI = f"http://127.0.0.1:{module.CALLBACK_PORT}/callback"
    return module


def expire(sign_in):
    sign_in._write({**sign_in._read(), "expires_at": time.time() - 1})


def test_importing_makes_no_call(sign_in, server):
    assert sign_in.is_signed_in() is False
    assert server.calls == []


def test_sign_in_use_and_sign_out(sign_in, server, capsys):
    sign_in.login(open_browser=server.browser({"code": "code"}))
    assert sign_in.is_signed_in() is True
    assert sign_in.access_token() == "access-1"
    assert "access-1" not in capsys.readouterr().out

    assert sign_in.logout() is True
    assert server.refresh_token is None
    assert sign_in.is_signed_in() is False
    assert sign_in.logout() is False


def test_only_this_user_can_read_the_saved_sign_in(sign_in, server):
    sign_in.login(open_browser=server.browser({"code": "code"}))
    if os.name == "posix":
        assert stat.S_IMODE(sign_in._file().stat().st_mode) == 0o600
        assert stat.S_IMODE(sign_in.FOLDER.stat().st_mode) == 0o700


def test_answers_from_another_sign_in_are_ignored(sign_in, server):
    sign_in.login(open_browser=server.browser(
        {"state": "someone else's", "code": "stolen"},
        {"iss": "https://example.com", "code": "stolen"},
        {"code": "code"},
    ))
    [(_, exchange)] = [call for call in server.calls if call[0] == "token"]
    assert exchange["code"] == "code"


def test_saying_no_in_the_browser(sign_in, server):
    with pytest.raises(sign_in.SignInError, match="not approved"):
        sign_in.login(open_browser=server.browser({"error": "access_denied"}))
    assert sign_in.is_signed_in() is False


def test_sign_in_gives_up_after_the_timeout(sign_in):
    with pytest.raises(sign_in.SignInError, match="too long"):
        sign_in.login(timeout=0, open_browser=lambda url: None)


def test_an_expired_token_is_renewed_once_for_all_threads(sign_in, server):
    sign_in.login(open_browser=server.browser({"code": "code"}))
    expire(sign_in)
    with ThreadPoolExecutor(8) as pool:
        tokens = set(pool.map(lambda _: sign_in.access_token(), range(8)))
    assert tokens == {"access-2"}


def test_an_ended_sign_in_is_forgotten(sign_in, server, caplog):
    sign_in.login(open_browser=server.browser({"code": "code"}))
    server.refresh_token = None
    expire(sign_in)
    with pytest.raises(sign_in.SignInError):
        sign_in.access_token()
    assert sign_in.is_signed_in() is False
    assert "supermemory_sign_in.py" in caplog.text


def test_sign_out_works_when_the_sign_in_has_already_ended(sign_in, server):
    sign_in.login(open_browser=server.browser({"code": "code"}))
    server.refresh_token = None
    assert sign_in.logout() is True
    assert sign_in.is_signed_in() is False


def test_a_network_problem_keeps_the_sign_in(sign_in, server):
    sign_in.login(open_browser=server.browser({"code": "code"}))
    expire(sign_in)
    server.offline = True
    for action in (sign_in.access_token, sign_in.logout):
        with pytest.raises(sign_in.SignInError, match="Could not reach"):
            action()
    assert sign_in.is_signed_in() is True

    server.offline = False
    assert sign_in.access_token() == "access-2"
