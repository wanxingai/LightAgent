import http.server
import json
import socketserver
import threading
from types import SimpleNamespace
from typing import Any

import pytest

from LightAgent import ClaudeMemClient, ClaudeMemMemory, LightAgent, MemoryPolicy
from LightAgent.claude_mem import (
    USER_AGENT,
    ClaudeMemConfig,
    ClaudeMemError,
    extract_observation_ids,
    redact_recursive,
    redact_sensitive_text,
    validate_worker_url,
)


class _MockWorkerState:
    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.saved_payloads: list[dict[str, Any]] = []
        self.search_observations: list[dict[str, Any]] = []
        self.semantic_response: dict[str, Any] = {"context": "", "count": 0}
        self.timeline_text: str = ""
        self.batch_payload_mode: str = "dict"
        self.force_status: int | None = None
        self.force_redirect: bool = False
        self.force_oversized: bool = False


class _ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


def _make_handler(state: _MockWorkerState):
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def _record_and_read(self) -> dict[str, Any] | None:
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(length) if length > 0 else b""
            body = json.loads(raw.decode("utf-8")) if raw else None
            state.requests.append(
                {
                    "method": self.command,
                    "path": self.path,
                    "headers": {k.lower(): v for k, v in self.headers.items()},
                    "body": body,
                }
            )
            return body

        def _send_json(self, code: int, payload: Any) -> None:
            encoded = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def _maybe_intercept(self) -> bool:
            if state.force_redirect:
                self.send_response(302)
                self.send_header("Location", "https://example.invalid/redirect")
                self.end_headers()
                return True
            if state.force_status is not None:
                self._send_json(state.force_status, {"error": "forced"})
                return True
            if state.force_oversized:
                blob = b'{"ok":true,"pad":"' + (b"a" * 4096) + b'"}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(blob)))
                self.end_headers()
                self.wfile.write(blob)
                return True
            return False

        def do_GET(self) -> None:
            self._record_and_read()
            if self._maybe_intercept():
                return
            if self.path == "/api/health":
                self._send_json(200, {"status": "ok", "worker": "mock"})
                return
            if self.path.startswith("/api/search"):
                self._send_json(
                    200,
                    {
                        "observations": state.search_observations,
                        "sessions": [
                            {"id": "s1", "project": "proj-alpha"},
                            {"id": "s2", "project": "proj-other"},
                        ],
                        "prompts": [
                            {"id": "p1", "project": "proj-alpha"},
                            {"id": "p2", "project": "proj-other"},
                        ],
                        "totalResults": len(state.search_observations),
                        "query": "decision",
                    },
                )
                return
            if self.path.startswith("/api/timeline"):
                self._send_json(
                    200,
                    {"content": [{"type": "text", "text": state.timeline_text}]},
                )
                return
            self._send_json(404, {"error": "not found"})

        def do_POST(self) -> None:
            body = self._record_and_read()
            if self._maybe_intercept():
                return
            if self.path == "/api/context/semantic":
                self._send_json(200, state.semantic_response)
                return
            if self.path == "/api/observations/batch":
                items = [
                    {
                        "id": 21,
                        "project": "proj-alpha",
                        "text": "Prefer opt-in memory adapters over core mutations.",
                    },
                    {
                        "id": 99,
                        "project": "proj-other",
                        "text": "Cross-project leak that must be filtered.",
                    },
                ]
                if state.batch_payload_mode == "list":
                    self._send_json(200, items)
                else:
                    self._send_json(200, {"observations": items})
                return
            if self.path == "/api/memory/save":
                assert isinstance(body, dict)
                state.saved_payloads.append(body)
                self._send_json(200, {"id": 77, "status": "saved"})
                return
            self._send_json(404, {"error": "not found"})

    return Handler


@pytest.fixture
def mock_worker():
    state = _MockWorkerState()
    server = _ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(state))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    try:
        yield f"http://{host}:{port}", state
    finally:
        server.shutdown()
        server.server_close()


def test_url_and_project_validation_fail_closed(mock_worker):
    base_url, state = mock_worker
    for bad_url in (
        "https://remote.example.com:37777",
        "http://user:pass@127.0.0.1:37777",
        "http://127.0.0.1:37777?token=abc",
        "http://127.0.0.1:37777/prefix",
    ):
        with pytest.raises(ClaudeMemError):
            validate_worker_url(bad_url)
    assert validate_worker_url("http://[::1]:37777/") == "http://[::1]:37777"
    assert (
        validate_worker_url("https://remote.example.com:37777", allow_remote=True)
        == "https://remote.example.com:37777"
    )

    with pytest.raises(ClaudeMemError):
        ClaudeMemMemory(base_url=base_url, project="   ")

    client = ClaudeMemClient(base_url, token="tok-abc")
    for bad_project in ("", "   ", None):
        with pytest.raises(ClaudeMemError):
            client.search(project=bad_project)  # type: ignore[arg-type]
        with pytest.raises(ClaudeMemError):
            client.semantic_context(query="abc", project=bad_project)  # type: ignore[arg-type]
        with pytest.raises(ClaudeMemError):
            client.timeline(project=bad_project, anchor=1)  # type: ignore[arg-type]
        with pytest.raises(ClaudeMemError):
            client.observations_batch(ids=[1], project=bad_project)  # type: ignore[arg-type]
        with pytest.raises(ClaudeMemError):
            client.save_memory(text="note", project=bad_project)  # type: ignore[arg-type]
    assert state.requests == []


def test_headers_no_browser_headers_and_read_filtering(mock_worker):
    base_url, state = mock_worker
    client = ClaudeMemClient(base_url, token="secret-tok")
    health = client.health()
    assert health["ok"] is True
    health_headers = state.requests[0]["headers"]
    assert health_headers["user-agent"] == USER_AGENT
    assert "x-claude-mem-token" not in health_headers
    assert "authorization" not in health_headers
    for browser_header in ("origin", "referer", "sec-fetch-site", "sec-fetch-mode"):
        assert browser_header not in health_headers

    state.search_observations = [
        {"id": 21, "project": "proj-alpha", "title": "Adapter ADR"},
        {"id": 99, "project": "proj-other", "title": "Cross-project"},
    ]
    res = client.search(project="proj-alpha", query="Adapter", limit=5)
    assert res["ok"] is True
    assert [o["id"] for o in res["observations"]] == [21]
    assert [s["id"] for s in res["sessions"]] == ["s1"]
    assert [p["id"] for p in res["prompts"]] == ["p1"]
    search_headers = state.requests[1]["headers"]
    assert search_headers["user-agent"] == USER_AGENT
    assert search_headers["x-claude-mem-token"] == "secret-tok"
    assert search_headers["authorization"] == "Bearer secret-tok"
    assert "origin" not in search_headers
    assert "referer" not in search_headers


def test_progressive_disclosure_routes_and_invariants(mock_worker):
    base_url, state = mock_worker
    client = ClaudeMemClient(base_url)

    skipped = client.semantic_context(query="ab", project="proj-alpha")
    assert skipped["skipped"] is True
    assert state.requests == []

    with pytest.raises(ClaudeMemError):
        client.timeline(project="proj-alpha")
    with pytest.raises(ClaudeMemError):
        client.timeline(project="proj-alpha", anchor=21, query="Adapter")
    assert state.requests == []

    state.search_observations = []
    state.semantic_response = {
        "context": "## Relevant Past Work\n- #21 Adapter ADR\n- #22 Follow-up",
        "count": 2,
    }
    state.timeline_text = "Timeline around #21 and #22"
    state.batch_payload_mode = "list"

    recall = client.progressive_recall(query="adapter", project="proj-alpha", limit=5)
    assert recall["ok"] is True
    assert [o["id"] for o in recall["observations"]] == [21]
    assert state.requests[0]["path"].startswith("/api/search?format=json")
    assert state.requests[1]["path"] == "/api/context/semantic"
    assert "anchor=21" in state.requests[2]["path"]
    assert "query=" not in state.requests[2]["path"]
    assert state.requests[3]["path"] == "/api/observations/batch"
    assert state.requests[3]["body"]["countAccess"] is False

    state.batch_payload_mode = "dict"
    tl = client.timeline(project="proj-alpha", query="adapter")
    assert tl["observation_ids"] == [21, 22]
    batch_dict = client.observations_batch(ids=[21], project="proj-alpha")
    assert [o["id"] for o in batch_dict["observations"]] == [21]


def test_pre_save_redaction_and_empty_skip(mock_worker):
    base_url, state = mock_worker
    assert redact_sensitive_text("<pri<private>x</private>vate>leak</private>") == ""
    assert redact_sensitive_text("keep <PRIVATE>secret tail") == "keep "

    client = ClaudeMemClient(base_url)
    skipped = client.save_memory(
        text="<private>outer <Private>inner</private> unclosed",
        project="proj-alpha",
    )
    assert skipped["skipped"] is True
    assert skipped["saved"] is False
    assert state.requests == []

    saved = client.save_memory(
        text="Decision <private>nested <Private>secret</private> tail_leak",
        title="ADR <private>ghp_1234567890abcdef</private> #1",
        metadata={
            "auth": "bearer myTopSecretToken123",
            "k_<private>hiddenKey</private>": [
                "safe",
                {"api_key": "sk-proj-abcdefghijklmnop", "aws": "AKIAIOSFODNN7EXAMPLE"},
            ],
            "pem": "-----BEGIN PRIVATE KEY-----\nabc\n-----END PRIVATE KEY-----",
        },
        project="proj-alpha",
    )
    assert saved["saved"] is True
    dumped = json.dumps(state.saved_payloads[0])
    for leak in (
        "secret",
        "tail_leak",
        "ghp_1234567890abcdef",
        "myTopSecretToken123",
        "hiddenKey",
        "sk-proj-abcdefghijklmnop",
        "AKIAIOSFODNN7EXAMPLE",
        "BEGIN PRIVATE KEY",
    ):
        assert leak not in dumped
    assert state.saved_payloads[0]["text"] == "Decision"
    assert state.saved_payloads[0]["title"] == "ADR  #1"


def test_lightagent_memory_protocol_integration_and_no_auto_save(mock_worker):
    base_url, state = mock_worker
    state.search_observations = [
        {"id": 21, "project": "proj-alpha", "title": "Adapter ADR"},
    ]
    state.timeline_text = "Context around #21"
    memory = ClaudeMemMemory(base_url=base_url, project="proj-alpha")

    calls = []

    def complete(**params):
        calls.append(params)
        msg = SimpleNamespace(content="noted", tool_calls=None)
        return SimpleNamespace(choices=[SimpleNamespace(message=msg)])

    agent = LightAgent(
        model="gpt-4o-mini",
        api_key="test-key",
        base_url="http://127.0.0.1:9/v1",
        memory=memory,
        memory_policy=MemoryPolicy(allow_unattributed_results=False),
        auto_discover_skills=False,
    )
    agent.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=complete)))

    reply = agent.run("adapter policy", user_id="alice")
    assert reply == "noted"
    user_prompt = calls[0]["messages"][-1]["content"]
    assert "Prefer opt-in memory adapters" in user_prompt
    assert "Cross-project leak" not in user_prompt
    # LightAgent.run calls store(), which must NOT silently POST /api/memory/save when auto_save=False
    assert not any(req["path"] == "/api/memory/save" for req in state.requests)

    # Explicit save_memory() persists safely
    explicit = memory.save_memory("Keep core.py clean.", user_id="alice", title="Guideline")
    assert explicit["saved"] is True
    assert state.saved_payloads[0]["project"] == "proj-alpha"


def test_offline_redirect_and_oversized_degrade_gracefully(mock_worker):
    base_url, state = mock_worker
    dead = _ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(state))
    dead_port = dead.server_address[1]
    dead.server_close()

    dead_mem = ClaudeMemMemory(base_url=f"http://127.0.0.1:{dead_port}", project="proj-alpha")
    assert dead_mem.client.health()["ok"] is False
    retrieved = dead_mem.retrieve("anything", user_id="alice")
    assert retrieved["results"] == []
    assert retrieved["offline"] is True
    assert dead_mem.save_memory("text", user_id="alice")["saved"] is False

    client = ClaudeMemClient(base_url)
    state.force_redirect = True
    assert client.search(project="proj-alpha", query="x")["ok"] is False
    state.force_redirect = False

    state.force_status = 503
    assert client.health()["ok"] is False
    state.force_status = None

    small = ClaudeMemClient(base_url, max_response_bytes=256)
    state.force_oversized = True
    assert small.health()["ok"] is False

    assert extract_observation_ids("See #10 and #20 and #10") == [10, 20]
    assert redact_recursive({"k": "ok"})["k"] == "ok"
    assert ClaudeMemConfig.from_env({"CLAUDE_MEM_URL": base_url}).base_url == base_url
