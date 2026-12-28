import http.server
import importlib.util
import json
import socketserver
import sys
import threading
import unittest
import urllib.parse
from pathlib import Path
from types import SimpleNamespace
from typing import Any


def _load_stdlib_module(module_name: str, filename: str):
    path = Path(__file__).resolve().parents[1] / "LightAgent" / filename
    spec = importlib.util.spec_from_file_location(module_name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


try:
    from LightAgent import ClaudeMemClient, ClaudeMemMemory, LightAgent, MemoryPolicy
    from LightAgent.claude_mem import (
        SUPPORTED_WORKER_VERSION,
        MAX_RESPONSE_BYTES,
        USER_AGENT,
        ClaudeMemConfig,
        ClaudeMemError,
        extract_observation_ids,
        parse_scoped_user_project,
        redact_recursive,
        redact_sensitive_text,
        scoped_user_project,
        validate_worker_url,
    )

    _HAS_LIGHTAGENT_CORE = True
except ModuleNotFoundError:
    _claude_mem = _load_stdlib_module("_lightagent_claude_mem_test", "claude_mem.py")
    _protocol = _load_stdlib_module("_lightagent_protocol_test", "protocol.py")
    ClaudeMemClient = _claude_mem.ClaudeMemClient
    ClaudeMemMemory = _claude_mem.ClaudeMemMemory
    ClaudeMemConfig = _claude_mem.ClaudeMemConfig
    ClaudeMemError = _claude_mem.ClaudeMemError
    SUPPORTED_WORKER_VERSION = _claude_mem.SUPPORTED_WORKER_VERSION
    MAX_RESPONSE_BYTES = _claude_mem.MAX_RESPONSE_BYTES
    USER_AGENT = _claude_mem.USER_AGENT
    extract_observation_ids = _claude_mem.extract_observation_ids
    parse_scoped_user_project = _claude_mem.parse_scoped_user_project
    redact_recursive = _claude_mem.redact_recursive
    redact_sensitive_text = _claude_mem.redact_sensitive_text
    scoped_user_project = _claude_mem.scoped_user_project
    validate_worker_url = _claude_mem.validate_worker_url
    MemoryPolicy = _protocol.MemoryPolicy
    LightAgent = None
    _HAS_LIGHTAGENT_CORE = False


class _MockWorkerState:
    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.saved_payloads: list[dict[str, Any]] = []
        self.search_observations: list[dict[str, Any]] = []
        self.search_sessions: list[dict[str, Any]] = []
        self.search_prompts: list[dict[str, Any]] = []
        self.batch_observations: list[dict[str, Any]] | None = None
        self.stored_by_project: dict[str, list[dict[str, Any]]] = {}
        self.ignore_project_filter: bool = False
        self.semantic_response: dict[str, Any] = {"context": "", "count": 0}
        self.timeline_text: str = ""
        self.batch_payload_mode: str = "dict"
        self.force_status: int | None = None
        self.force_redirect: bool = False
        self.force_oversized: bool = False
        self._next_id: int = 100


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

        def _all_stored(self) -> list[dict[str, Any]]:
            out: list[dict[str, Any]] = []
            for items in state.stored_by_project.values():
                out.extend(items)
            return out

        def do_GET(self) -> None:
            self._record_and_read()
            if self._maybe_intercept():
                return
            parsed = urllib.parse.urlsplit(self.path)
            qs = urllib.parse.parse_qs(parsed.query)
            if parsed.path == "/api/health":
                self._send_json(200, {"status": "ok", "worker": "mock"})
                return
            if parsed.path == "/api/search":
                req_project = (qs.get("project") or [""])[0]
                if state.search_observations:
                    obs = list(state.search_observations)
                elif state.ignore_project_filter:
                    obs = self._all_stored()
                else:
                    obs = list(state.stored_by_project.get(req_project, []))
                sessions = list(state.search_sessions) if state.search_sessions else [
                    {"id": "s1", "project": req_project},
                    {"id": "s2", "project": "proj-other"},
                    {"id": "s3"},
                ]
                prompts = list(state.search_prompts) if state.search_prompts else [
                    {"id": "p1", "project": req_project},
                    {"id": "p2", "project": "proj-other"},
                    {"id": "p3", "project": None},
                ]
                self._send_json(
                    200,
                    {
                        "observations": obs,
                        "sessions": sessions,
                        "prompts": prompts,
                        "totalResults": len(obs),
                        "query": (qs.get("query") or [""])[0],
                    },
                )
                return
            if parsed.path == "/api/timeline":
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
                assert isinstance(body, dict)
                req_ids = set(body.get("ids") or [])
                req_project = body.get("project") or ""
                if state.batch_observations is not None:
                    items = list(state.batch_observations)
                elif state.ignore_project_filter:
                    items = self._all_stored()
                else:
                    items = [
                        row
                        for row in state.stored_by_project.get(req_project, [])
                        if not req_ids or row.get("id") in req_ids
                    ]
                if state.batch_payload_mode == "list":
                    self._send_json(200, items)
                else:
                    self._send_json(200, {"observations": items})
                return
            if self.path == "/api/memory/save":
                assert isinstance(body, dict)
                state.saved_payloads.append(body)
                obs_id = state._next_id
                state._next_id += 1
                proj = body.get("project", "")
                row: dict[str, Any] = {
                    "id": obs_id,
                    "project": proj,
                    "text": body.get("text", ""),
                    "title": body.get("title", ""),
                }
                state.stored_by_project.setdefault(proj, []).append(row)
                self._send_json(200, {"id": obs_id, "status": "saved"})
                return
            self._send_json(404, {"error": "not found"})

    return Handler


class ClaudeMemTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self.state = _MockWorkerState()
        self.server = _ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(self.state))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        host, port = self.server.server_address
        self.base_url = f"http://{host}:{port}"

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class TestClaudeMemIsolationAndSecurity(ClaudeMemTestBase):
    def test_url_project_and_namespace_validation_fail_closed(self) -> None:
        self.assertEqual(SUPPORTED_WORKER_VERSION, "claude-mem@17.18.1")
        for bad_url in (
            "https://remote.example.com:37777",
            "http://user:pass@127.0.0.1:37777",
            "http://127.0.0.1:37777?token=abc",
            "http://127.0.0.1:37777/prefix",
        ):
            with self.assertRaises(ClaudeMemError):
                validate_worker_url(bad_url)
        self.assertEqual(
            validate_worker_url("http://[::1]:37777/"),
            "http://[::1]:37777",
        )
        self.assertEqual(
            validate_worker_url("https://remote.example.com:37777", allow_remote=True),
            "https://remote.example.com:37777",
        )

        # Collision-free per-user namespace encoding
        ns_1 = scoped_user_project("a:b", "c")
        ns_2 = scoped_user_project("a", "b:c")
        self.assertNotEqual(ns_1, ns_2)
        self.assertEqual(parse_scoped_user_project(ns_1), ("a:b", "c"))
        self.assertEqual(parse_scoped_user_project(ns_2), ("a", "b:c"))
        self.assertEqual(
            parse_scoped_user_project(scoped_user_project(None, "tenant:alice")),
            (None, "tenant:alice"),
        )
        for invalid_ns in (None, "", "proj-alpha", "project:a:b:user:c", "project::user:a", "user:a:b"):
            self.assertIsNone(parse_scoped_user_project(invalid_ns))

        with self.assertRaises(ClaudeMemError):
            ClaudeMemMemory(base_url=self.base_url, project="   ")

        client = ClaudeMemClient(self.base_url, token="tok-abc")
        for bad_project in ("", "   ", None):
            with self.assertRaises(ClaudeMemError):
                client.search(project=bad_project)  # type: ignore[arg-type]
            with self.assertRaises(ClaudeMemError):
                client.semantic_context(query="abc", project=bad_project)  # type: ignore[arg-type]
            with self.assertRaises(ClaudeMemError):
                client.timeline(project=bad_project, anchor=1)  # type: ignore[arg-type]
            with self.assertRaises(ClaudeMemError):
                client.observations_batch(ids=[1], project=bad_project)  # type: ignore[arg-type]
            with self.assertRaises(ClaudeMemError):
                client.save_memory(text="note", project=bad_project)  # type: ignore[arg-type]
        self.assertEqual(self.state.requests, [])

    def test_two_users_sharing_a_project_are_strictly_isolated(self) -> None:
        memory = ClaudeMemMemory(base_url=self.base_url, project="shared-proj")

        alice_ns = scoped_user_project("shared-proj", "alice")
        bob_ns = scoped_user_project("shared-proj", "bob")
        self.assertNotEqual(alice_ns, bob_ns)

        # Save distinct durable memories for Alice and Bob in the same logical project
        save_alice = memory.save_memory("Alice prefers concise summaries.", user_id="alice")
        save_bob = memory.save_memory("Bob prefers verbose checklists.", user_id="bob")
        self.assertTrue(save_alice["saved"])
        self.assertTrue(save_bob["saved"])
        self.assertEqual(self.state.saved_payloads[0]["project"], alice_ns)
        self.assertEqual(self.state.saved_payloads[1]["project"], bob_ns)

        # Even if a buggy/adversarial worker ignores the project query parameter
        # and returns BOTH users' rows, each user only sees their own verified namespace.
        self.state.ignore_project_filter = True

        alice_res = memory.retrieve("prefers", user_id="alice")
        bob_res = memory.retrieve("prefers", user_id="bob")

        self.assertEqual([r["memory"] for r in alice_res["results"]], ["Alice prefers concise summaries."])
        self.assertEqual([r["user_id"] for r in alice_res["results"]], ["alice"])
        self.assertEqual([r["project"] for r in alice_res["results"]], ["shared-proj"])
        self.assertEqual([r["scoped_project"] for r in alice_res["results"]], [alice_ns])

        self.assertEqual([r["memory"] for r in bob_res["results"]], ["Bob prefers verbose checklists."])
        self.assertEqual([r["user_id"] for r in bob_res["results"]], ["bob"])
        self.assertEqual([r["project"] for r in bob_res["results"]], ["shared-proj"])
        self.assertEqual([r["scoped_project"] for r in bob_res["results"]], [bob_ns])

        # Raw observations and timeline payloads must NOT leak into MemoryProtocol results
        self.assertNotIn("observations", alice_res)
        self.assertNotIn("timeline", alice_res)
        self.assertFalse(any(req["path"].startswith("/api/timeline") for req in self.state.requests))

        # MemoryPolicy(allow_unattributed_results=False) accepts Alice's verified records and rejects Bob's
        policy = MemoryPolicy(allow_unattributed_results=False)
        self.assertTrue(policy.allows_result(alice_res["results"][0], "alice", "alice"))
        self.assertFalse(policy.allows_result(bob_res["results"][0], "alice", "alice"))

    def test_unscoped_mismatched_and_conflicting_records_are_rejected(self) -> None:
        memory = ClaudeMemMemory(base_url=self.base_url, project="proj-alpha")
        alice_ns = scoped_user_project("proj-alpha", "alice")
        bob_ns = scoped_user_project("proj-alpha", "bob")
        other_ns = scoped_user_project("proj-other", "alice")

        # Search index returns valid record plus unscoped/mismatched records
        self.state.search_observations = [
            {"id": 1, "project": alice_ns, "title": "Valid namespace-only"},
            {"id": 2, "project": alice_ns, "title": "Valid explicit user", "user_id": "alice"},
            {"id": 3, "title": "Missing project key"},
            {"id": 4, "project": None, "title": "Null project"},
            {"id": 5, "project": "proj-alpha", "title": "Un-namespaced shared project"},
            {"id": 6, "project": bob_ns, "title": "Other user in same project"},
            {"id": 7, "project": other_ns, "title": "Same user in other project"},
        ]
        # Batch returns valid + every kind of unscoped/mismatched/conflicting record
        self.state.batch_observations = [
            {"id": 1, "project": alice_ns, "text": "Valid namespace record"},
            {
                "id": 2,
                "project": alice_ns,
                "user_id": "alice",
                "metadata": {"user_id": "alice", "project": "proj-alpha", "scoped_project": alice_ns},
                "text": "Valid explicit record",
            },
            {"id": 3, "text": "Unscoped missing project"},
            {"id": 4, "project": None, "text": "Unscoped null project"},
            {"id": 5, "project": "proj-alpha", "text": "Un-namespaced shared project leak"},
            {"id": 6, "project": bob_ns, "text": "Cross-user leak"},
            {"id": 7, "project": other_ns, "text": "Cross-project leak"},
            {"id": 8, "project": alice_ns, "user_id": "bob", "text": "Conflicting top-level user_id"},
            {"id": 9, "project": alice_ns, "userId": "bob", "text": "Conflicting top-level userId"},
            {
                "id": 10,
                "project": alice_ns,
                "metadata": {"user_id": "bob"},
                "text": "Conflicting metadata user_id",
            },
            {
                "id": 11,
                "project": alice_ns,
                "metadata": {"userId": "   "},
                "text": "Blank metadata userId",
            },
            {
                "id": 12,
                "project": alice_ns,
                "metadata": {"project": "proj-other"},
                "text": "Conflicting metadata project",
            },
            {
                "id": 13,
                "project": alice_ns,
                "metadata": {"scoped_project": bob_ns},
                "text": "Conflicting metadata scoped_project",
            },
            {
                "id": 14,
                "project": alice_ns,
                "metadata": "not-a-dict",
                "text": "Malformed non-dict metadata",
            },
        ]

        res = memory.retrieve("valid", user_id="alice")
        self.assertEqual(
            [item["memory"] for item in res["results"]],
            ["Valid namespace record", "Valid explicit record"],
        )
        self.assertEqual(res["results"][0]["metadata"]["attribution_source"], "isolated_project_namespace")
        self.assertEqual(res["results"][1]["metadata"]["attribution_source"], "explicit_record")
        self.assertNotIn("observations", res)
        self.assertNotIn("timeline", res)

        # With require_explicit_user_id=True, namespace-only record #1 is also rejected
        strict_memory = ClaudeMemMemory(
            base_url=self.base_url,
            project="proj-alpha",
            require_explicit_user_id=True,
        )
        strict_res = strict_memory.retrieve("valid", user_id="alice")
        self.assertEqual([item["memory"] for item in strict_res["results"]], ["Valid explicit record"])

        # Low-level client also fails closed on missing/None/mismatched project
        client = ClaudeMemClient(self.base_url)
        client_search = client.search(project=alice_ns, query="valid")
        self.assertEqual([o["id"] for o in client_search["observations"]], [1, 2])
        self.assertEqual([s["id"] for s in client_search["sessions"]], ["s1"])
        self.assertEqual([p["id"] for p in client_search["prompts"]], ["p1"])

    def test_disabled_writes_real_boolean_auto_save_and_conflicting_write_metadata(self) -> None:
        # Non-boolean auto_save values must be rejected outright with 0 HTTP calls
        for bad_auto_save in (1, 0, "true", "false", "yes", None, [True]):
            with self.assertRaises(ClaudeMemError):
                ClaudeMemMemory(
                    base_url=self.base_url,
                    project="proj-alpha",
                    auto_save=bad_auto_save,  # type: ignore[arg-type]
                )
        for bad_flag in (1, "true", None):
            with self.assertRaises(ClaudeMemError):
                ClaudeMemMemory(
                    base_url=self.base_url,
                    project="proj-alpha",
                    require_explicit_user_id=bad_flag,  # type: ignore[arg-type]
                )
        self.assertEqual(self.state.requests, [])

        # Default auto_save=False refuses store() with 0 HTTP calls
        mem_disabled = ClaudeMemMemory(base_url=self.base_url, project="proj-alpha")
        skipped = mem_disabled.store("Do not persist", user_id="alice")
        self.assertEqual(skipped["stored"], False)
        self.assertEqual(skipped["skipped"], True)
        self.assertEqual(skipped["reason"], "auto_save_disabled")
        self.assertEqual(self.state.requests, [])

        # Even if auto_save attribute is mutated to a truthy non-bool, store() refuses with 0 HTTP calls
        for mutated in (1, "true"):
            mem_disabled.auto_save = mutated  # type: ignore[assignment]
            refused = mem_disabled.store("Still do not persist", user_id="alice")
            self.assertEqual(refused["stored"], False)
            self.assertEqual(refused["reason"], "auto_save_disabled")
        self.assertEqual(self.state.requests, [])

        # Conflicting ownership metadata on writes is rejected before any HTTP call
        mem_enabled = ClaudeMemMemory(base_url=self.base_url, project="proj-alpha", auto_save=True)
        bob_ns = scoped_user_project("proj-alpha", "bob")
        for bad_meta in (
            {"user_id": "bob"},
            {"userId": "bob"},
            {"user_id": ""},
            {"user_id": 123},
            {"project": "proj-other"},
            {"project": bob_ns},
            {"scoped_project": bob_ns},
            {"scoped_project": "proj-alpha"},
        ):
            with self.assertRaises(ClaudeMemError):
                mem_enabled.store("note", user_id="alice", metadata=bad_meta)
            with self.assertRaises(ClaudeMemError):
                mem_enabled.save_memory("note", user_id="alice", metadata=bad_meta)
        self.assertEqual(self.state.requests, [])

        # Real boolean auto_save=True with matching metadata persists to isolated namespace
        alice_ns = scoped_user_project("proj-alpha", "alice")
        stored = mem_enabled.store(
            "Explicit opt-in memory <private>secret</private>",
            user_id="alice",
            metadata={"user_id": "alice", "project": "proj-alpha", "source": "user"},
        )
        self.assertTrue(stored["saved"])
        self.assertEqual(len(self.state.saved_payloads), 1)
        self.assertEqual(self.state.saved_payloads[0]["project"], alice_ns)
        self.assertEqual(self.state.saved_payloads[0]["text"], "Explicit opt-in memory")
        self.assertEqual(self.state.saved_payloads[0]["metadata"]["user_id"], "alice")
        self.assertEqual(self.state.saved_payloads[0]["metadata"]["scoped_project"], alice_ns)

    def test_headers_no_browser_headers_and_progressive_routes(self) -> None:
        client = ClaudeMemClient(self.base_url, token="secret-tok")
        health = client.health()
        self.assertTrue(health["ok"])
        health_headers = self.state.requests[0]["headers"]
        self.assertEqual(health_headers["user-agent"], USER_AGENT)
        self.assertNotIn("x-claude-mem-token", health_headers)
        self.assertNotIn("authorization", health_headers)
        for browser_header in ("origin", "referer", "sec-fetch-site", "sec-fetch-mode"):
            self.assertNotIn(browser_header, health_headers)

        skipped = client.semantic_context(query="ab", project="proj-alpha")
        self.assertTrue(skipped["skipped"])

        with self.assertRaises(ClaudeMemError):
            client.timeline(project="proj-alpha")
        with self.assertRaises(ClaudeMemError):
            client.timeline(project="proj-alpha", anchor=21, query="Adapter")

        self.state.search_observations = []
        self.state.semantic_response = {
            "context": "## Relevant Past Work\n- #21 Adapter ADR\n- #22 Follow-up",
            "count": 2,
        }
        self.state.timeline_text = "## Timeline\n- #21 Adapter ADR\n- #22 Follow-up"
        self.state.batch_observations = [
            {"id": 21, "project": "proj-alpha", "text": "Prefer opt-in adapters."},
            {"id": 99, "project": "proj-other", "text": "Cross-project leak."},
            {"id": 100, "text": "Unscoped leak."},
        ]
        self.state.batch_payload_mode = "list"

        short_recall = client.progressive_recall(query="adapter", project="proj-alpha", limit=5)
        self.assertEqual(short_recall["observations"], [])
        self.assertIsNone(short_recall["semantic"])
        self.state.requests = [self.state.requests[0]]

        recall = client.progressive_recall(query="adapter isolation design", project="proj-alpha", limit=5)
        self.assertTrue(recall["ok"])
        self.assertEqual([o["id"] for o in recall["observations"]], [21])
        self.assertTrue(self.state.requests[1]["path"].startswith("/api/search?format=json"))
        self.assertEqual(self.state.requests[1]["headers"]["x-claude-mem-token"], "secret-tok")
        self.assertEqual(self.state.requests[1]["headers"]["authorization"], "Bearer secret-tok")
        self.assertEqual(self.state.requests[2]["path"], "/api/context/semantic")
        self.assertIn("anchor=21", self.state.requests[3]["path"])
        self.assertNotIn("query=", self.state.requests[3]["path"])
        self.assertEqual(self.state.requests[4]["path"], "/api/observations/batch")
        self.assertIs(self.state.requests[4]["body"]["countAccess"], False)

        self.state.batch_payload_mode = "dict"
        tl = client.timeline(project="proj-alpha", query="adapter")
        self.assertEqual(tl["observation_ids"], [21, 22])
        batch_dict = client.observations_batch(ids=[21], project="proj-alpha")
        self.assertEqual([o["id"] for o in batch_dict["observations"]], [21])

    def test_pre_save_redaction_and_empty_skip(self) -> None:
        self.assertEqual(redact_sensitive_text("<pri<private>x</private>vate>leak</private>"), "")
        self.assertEqual(redact_sensitive_text("keep <PRIVATE>secret tail"), "keep ")

        client = ClaudeMemClient(self.base_url)
        skipped = client.save_memory(
            text="<private>outer <Private>inner</private> unclosed",
            project="proj-alpha",
        )
        self.assertTrue(skipped["skipped"])
        self.assertFalse(skipped["saved"])
        self.assertEqual(self.state.requests, [])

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
        self.assertTrue(saved["saved"])
        dumped = json.dumps(self.state.saved_payloads[0])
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
            self.assertNotIn(leak, dumped)
        self.assertEqual(self.state.saved_payloads[0]["text"], "Decision")
        self.assertEqual(self.state.saved_payloads[0]["title"], "ADR  #1")

    def test_offline_redirect_and_oversized_degrade_gracefully(self) -> None:
        dead = _ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(self.state))
        dead_port = dead.server_address[1]
        dead.server_close()

        dead_mem = ClaudeMemMemory(base_url=f"http://127.0.0.1:{dead_port}", project="proj-alpha")
        self.assertFalse(dead_mem.client.health()["ok"])
        retrieved = dead_mem.retrieve("anything", user_id="alice")
        self.assertEqual(retrieved["results"], [])
        self.assertTrue(retrieved["offline"])
        self.assertNotIn("observations", retrieved)
        self.assertNotIn("timeline", retrieved)
        self.assertFalse(dead_mem.save_memory("text", user_id="alice")["saved"])

        client = ClaudeMemClient(self.base_url)
        self.state.force_redirect = True
        self.assertFalse(client.search(project="proj-alpha", query="x")["ok"])
        self.state.force_redirect = False

        self.state.force_status = 503
        self.assertFalse(client.health()["ok"])
        self.state.force_status = None

        small = ClaudeMemClient(self.base_url, max_response_bytes=256)
        self.state.force_oversized = True
        self.assertFalse(small.health()["ok"])

        self.assertEqual(extract_observation_ids("See #10 and PR #79"), [])
        self.assertEqual(extract_observation_ids("- #10 First\n- #20 Second\n- #10 Dup"), [10, 20])
        self.assertEqual(redact_recursive({"k": "ok"})["k"], "ok")
        self.assertEqual(
            ClaudeMemConfig.from_env({"CLAUDE_MEM_URL": self.base_url}).base_url,
            self.base_url,
        )

    @unittest.skipUnless(_HAS_LIGHTAGENT_CORE, "LightAgent core optional runtime dependencies not installed")
    def test_lightagent_memory_protocol_integration_and_no_auto_save(self) -> None:
        alice_ns = scoped_user_project("proj-alpha", "alice")
        bob_ns = scoped_user_project("proj-alpha", "bob")
        self.state.search_observations = [
            {"id": 21, "project": alice_ns, "title": "Alice ADR"},
            {"id": 99, "project": bob_ns, "title": "Bob ADR"},
            {"id": 100, "title": "Unscoped ADR"},
        ]
        self.state.batch_observations = [
            {"id": 21, "project": alice_ns, "text": "Prefer opt-in memory adapters over core mutations."},
            {"id": 99, "project": bob_ns, "text": "Bob private note that must not leak."},
            {"id": 100, "text": "Unscoped note that must not leak."},
        ]
        memory = ClaudeMemMemory(base_url=self.base_url, project="proj-alpha")

        calls: list[dict[str, Any]] = []

        def complete(**params):
            calls.append(params)
            msg = SimpleNamespace(content="noted", tool_calls=None)
            return SimpleNamespace(choices=[SimpleNamespace(message=msg)])

        assert LightAgent is not None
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
        self.assertEqual(reply, "noted")
        user_prompt = calls[0]["messages"][-1]["content"]
        self.assertIn("Prefer opt-in memory adapters", user_prompt)
        self.assertNotIn("Bob private note", user_prompt)
        self.assertNotIn("Unscoped note", user_prompt)
        self.assertFalse(any(req["path"] == "/api/memory/save" for req in self.state.requests))

        explicit = memory.save_memory("Keep core.py clean.", user_id="alice", title="Guideline")
        self.assertTrue(explicit["saved"])
        self.assertEqual(self.state.saved_payloads[0]["project"], alice_ns)



    def test_r2_hardening_invariants_and_strict_json(self) -> None:
        import http.client
        from unittest import mock

        self.assertEqual(MAX_RESPONSE_BYTES, 1_048_576)

        # Config/client token masking and URL/token validation.
        cfg = ClaudeMemConfig(token="secret-tok-123")
        self.assertNotIn("secret-tok-123", repr(cfg))
        client = ClaudeMemClient(self.base_url, token="secret-tok-123")
        self.assertNotIn("secret-tok-123", repr(client))

        for bad_url in (
            "http://127.0.0.1%2eexample.com:37777",
            "http://remote.example.com:37777",
        ):
            with self.assertRaises(ClaudeMemError):
                validate_worker_url(bad_url, allow_remote=True)

        self.assertEqual(
            validate_worker_url("http://[::ffff:127.0.0.1]:37777"),
            "http://[::ffff:127.0.0.1]:37777",
        )
        for bad_tok in ("tok space", "tok\u00e9", "tok\nline"):
            with self.assertRaises(ClaudeMemError):
                ClaudeMemClient(self.base_url, token=bad_tok)

        # Quote-aware linear-time <private> scrubbing.
        self.assertEqual(
            redact_sensitive_text('keep <private reason="a>b">HIDDEN</private> after'),
            "keep  after",
        )
        self.assertEqual(
            redact_sensitive_text('keep <private reason="x<y">HIDDEN</private> end'),
            "keep  end",
        )

        # Multiline User Prompt isolation and <=20-digit ID bounds.
        tl_text = "\n".join(
            [
                "- #17 Fix parsing of User Prompt #1",
                "### User Prompt #1",
                "PR #79 and #88",
                "| #79 | Ready |",
                "## Related PRs",
                "- #991 unrelated bullet",
                "| ID | Time | T | Title |",
                "|---|---|---|---|",
                "| #101 | 10:00 | decision | Real observation |",
                "| #999999999999999999999 | 10:01 | bugfix | Oversized ID |",
                "Observation #202 followed up on PR #404",
            ]
        )
        self.assertEqual(extract_observation_ids(tl_text), [17, 101, 202])

        # Multiline timeline query-echo isolation (no match & with real rows) and obs_type vs type preservation.
        self.assertEqual(
            extract_observation_ids('Timeline for query: "Review PRs:\n- #79 Fix parser"\nNo matches found.'),
            [],
        )
        self.assertEqual(
            extract_observation_ids(
                'No observations found matching "Review PRs:\n- #79 Fix parser". Try a different search query.'
            ),
            [],
        )
        self.assertEqual(
            extract_observation_ids(
                '# Timeline for query: "Review PRs:\n- #79 Fix parser"\n'
                "| ID | Time | T | Title | Tokens |\n"
                "|---|---|---|---|---|\n"
                "| #17 | 10:00 | decision | Auth | ~40 |\n"
                "| #23 | 10:05 | bugfix | Keys | ~35 |"
            ),
            [17, 23],
        )

        self.state.requests.clear()
        self.state.timeline_text = 'Timeline for query: "Review PRs:\n- #79 Fix parser"\nNo matches found.'
        tl_echo = client.timeline(project="proj-alpha", query="Review PRs:\n- #79 Fix parser")
        self.assertEqual(tl_echo["observation_ids"], [])
        self.assertEqual(tl_echo["text"], self.state.timeline_text)

        self.state.requests.clear()
        client.search(project="proj-alpha", query="auth", obs_type="bugfix")
        self.assertIn("obs_type=bugfix", self.state.requests[-1]["path"])
        self.assertNotIn("&type=", self.state.requests[-1]["path"])
        client.search(project="proj-alpha", query="auth", obs_type="decision", result_type="observations")
        self.assertIn("obs_type=decision", self.state.requests[-1]["path"])
        self.assertIn("type=observations", self.state.requests[-1]["path"])
        client.search(project="proj-alpha", query="auth", obs_type="observations")
        self.assertIn("obs_type=observations", self.state.requests[-1]["path"])
        self.assertNotIn("&type=", self.state.requests[-1]["path"])

        with self.assertRaises(ClaudeMemError):
            client.timeline(project="proj-alpha", anchor=10**20)
        with self.assertRaises(ClaudeMemError):
            client.observations_batch(ids=[10**20], project="proj-alpha")

        # Strict JSON (NaN, >4300-digit int, >64 depth), Content-Length, and health/refusal checks.
        class _FakeResp:
            def __init__(self, status: int, headers: list[tuple[str, str]], body: bytes):
                self.status = status
                self.headers = http.client.HTTPMessage()
                for k, v in headers:
                    self.headers.add_header(k, v)
                self._body = body
                self._offset = 0

            def read(self, n: int = -1) -> bytes:
                chunk = self._body[self._offset : self._offset + n] if n >= 0 else self._body[self._offset :]
                self._offset += len(chunk)
                return chunk

        class _FakeConn:
            sock = None
            def __init__(self, resp: _FakeResp):
                self._resp = resp
            def request(self, *args, **kwargs):
                return None
            def getresponse(self):
                return self._resp
            def close(self):
                return None

        with mock.patch("http.client.HTTPConnection", return_value=_FakeConn(_FakeResp(200, [("Content-Length", "11")], b'{"v": NaN}'))):
            self.assertFalse(client.health()["ok"])
        huge = ('{"n": ' + ("9" * 4305) + "}").encode("utf-8")
        with mock.patch("http.client.HTTPConnection", return_value=_FakeConn(_FakeResp(200, [("Content-Length", str(len(huge)))], huge))):
            self.assertFalse(client.health()["ok"])
        deep = (b"[" * 70) + b"1" + (b"]" * 70)
        with mock.patch("http.client.HTTPConnection", return_value=_FakeConn(_FakeResp(200, [("Content-Length", str(len(deep)))], deep))):
            self.assertFalse(client.search(project="proj-alpha", query="auth")["ok"])
        with mock.patch("http.client.HTTPConnection", return_value=_FakeConn(_FakeResp(200, [("Content-Length", "12")], b'{"ok":false}'))):
            self.assertFalse(client.health()["ok"])
        with mock.patch("http.client.HTTPConnection", return_value=_FakeConn(_FakeResp(200, [("Content-Length", "+15")], b'{"status":"ok"}'))):
            self.assertFalse(client.health()["ok"])

        # Zero semantic fallback on security refusal (302 redirect on search).
        self.state.requests.clear()
        self.state.force_redirect = True
        refused = client.progressive_recall(query="a long enough semantic query string", project="proj-alpha")
        self.assertTrue(refused["offline"])
        self.assertEqual(len(self.state.requests), 1)
        self.state.force_redirect = False


if __name__ == "__main__":
    unittest.main()
