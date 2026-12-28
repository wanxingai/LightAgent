"""Deterministic Codex CLI boundary tests. No CLI login or network required."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from LightAgent import BackendRequest, BackendSessionStore, CodexBackend, SecurityContext
from LightAgent.backends import codex
from LightAgent.backends.process import ProcessResult


@pytest.fixture
def backend(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    engine = CodexBackend(session_store=BackendSessionStore(tmp_path / "state"))
    probe = SimpleNamespace(backend="codex", version="0.160.0", limitations=[])
    monkeypatch.setattr(engine, "_probe", lambda token, expires: ("codex", probe))
    return engine


def execute(backend, tmp_path, observe):
    root = str((tmp_path / "workspace").resolve())
    context = SecurityContext(resources=frozenset({root}), network_allowed=True)
    request = BackendRequest("offline", root, context, timeout=10, on_event=observe)
    return asyncio.run(backend.execute(request))


@pytest.mark.parametrize("kind", ["turn.failed", "error"])
def test_codex_error_is_actionable_without_echoing_provider_details(backend, tmp_path, monkeypatch, kind):
    def cli(*args, on_stdout_line, **kwargs):
        event = {"type": kind, "error": {"message": "401 unauthorized private-detail"}}
        on_stdout_line(json.dumps(event).encode())
        return ProcessResult(1, "", "private-stderr", False, "completed")

    monkeypatch.setattr(codex, "run_process", cli)
    events = []
    result = execute(backend, tmp_path, events.append)
    assert result.status == "failed"
    assert "codex login status" in result.error
    assert "private-" not in repr((result, events))
    assert events[-1].type == "backend.finished"


@pytest.mark.parametrize("stop", ["cancelled", "timed_out"])
def test_codex_rechecks_deadline_and_cancellation_after_probe(backend, tmp_path, monkeypatch, stop):
    now = [0]
    monkeypatch.setattr(codex, "time", SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(codex, "run_process", lambda *a, **kw: pytest.fail("unexpected CLI launch"))
    probe = backend._probe

    def interrupt(token, expires):
        if stop == "cancelled":
            token.cancel()
        else:
            now[0] = expires
        return probe(token, expires)

    monkeypatch.setattr(backend, "_probe", interrupt)
    events = []
    result = execute(backend, tmp_path, events.append)
    assert result.status == stop
    assert not any(e.type == "backend.started" for e in events)


@pytest.mark.parametrize("timeout", [0, -1, float("inf"), float("nan")])
def test_codex_probe_requires_bounded_timeout(backend, timeout):
    with pytest.raises(ValueError, match="timeout"):
        backend.probe(timeout=timeout)
