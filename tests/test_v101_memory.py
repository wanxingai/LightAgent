"""Core memory contracts; no external graph or adapter required."""

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from LightAgent import LightAgent, MemoryPolicy, MemoryPromotionDecision


@pytest.mark.parametrize("item", [
    {},
    {"user_id": "tenant:alice", "metadata": {"userId": "bob"}},
    {"userId": "alice", "metadata": {"user_id": "other:alice"}},
    {"user_id": "alice", "userId": "bob"},
    {"metadata": {"user_id": "alice", "userId": "bob"}},
    {"user_id": " ", "metadata": {"user_id": "alice"}},
])
def test_strict_memory_requires_consistent_attribution(item):
    policy = MemoryPolicy(namespace="tenant", allow_unattributed_results=False)
    assert not policy.allows_result(item, "tenant:alice", "alice")


def test_strict_memory_accepts_matching_scoped_and_raw_identity():
    policy = MemoryPolicy(namespace="tenant", allow_unattributed_results=False)
    item = {"user_id": "tenant:alice", "metadata": {"userId": "alice"}}
    assert policy.allows_result(item, "tenant:alice", "alice")
    assert MemoryPolicy().allows_result({}, "alice", "alice")


def test_promotion_preserves_utc_timestamp_format():
    saved = []

    class Memory:
        def retrieve(self, query, user_id):
            return {"results": []}

        def store(self, data, user_id, metadata=None):
            saved.append(metadata)

    policy = MemoryPolicy(memory_promotion_admission=lambda *args: MemoryPromotionDecision.approve())
    agent = LightAgent(model="test", api_key="offline", memory=Memory(), memory_policy=policy,
                       auto_discover_skills=False)
    agent.self_learning = True
    reply = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="ok", tool_calls=None))])
    agent.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **kw: reply)))
    before = datetime.now(timezone.utc)
    agent.run("hello", user_id="alice")
    timestamp = saved[-1]["promoted_at"]
    assert timestamp.endswith("Z")
    assert before <= datetime.fromisoformat(timestamp[:-1] + "+00:00") <= datetime.now(timezone.utc)
