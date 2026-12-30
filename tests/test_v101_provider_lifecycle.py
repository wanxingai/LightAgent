"""Offline Provider contracts for scoped ownership and async cleanup."""

import asyncio

import pytest

from LightAgent import BaseCapabilityProvider, CapabilityRegistry, CapabilitySpec, RuntimeContext


class ScopedReader(BaseCapabilityProvider):
    name = "reader"

    def __init__(self, timeout=None):
        super().__init__([CapabilitySpec("fixture.read", read=True, timeout=timeout)])
        self.entered = asyncio.Event()
        self.active = 0

    async def invoke(self, capability, *, wait=False):
        self.active += 1
        self.entered.set()
        try:
            if wait:
                await asyncio.Event().wait()
            return self.context.session_id
        finally:
            self.active -= 1


def test_same_name_session_providers_keep_independent_lifecycles():
    async def scenario():
        audit = []
        registry = CapabilityRegistry(audit=lambda kind, data: audit.append((kind, data)))
        first = RuntimeContext(session_id="first")
        second = RuntimeContext(session_id="second")
        a = registry.register(ScopedReader(), scope="session", owner_id=first.session_id)
        b = registry.register(ScopedReader(), scope="session", owner_id=second.session_id)
        await registry.mount(first)
        assert a.started and not b.mounted
        await registry.mount(second)
        await registry.reload("reader", {"api_key": "fixture-only"}, first)
        assert not b.config
        assert await registry.invoke("fixture.read", context=first) == "first"
        assert await registry.unregister("reader", scope="session", owner_id="first")
        assert not a.mounted and a.context is None
        with pytest.raises(LookupError):
            await registry.invoke("fixture.read", context=first)
        assert await registry.invoke("fixture.read", context=second) == "second"
        await registry.stop(second)
        assert not b.started and b.context is None
        assert "fixture-only" not in repr(audit)
        assert [(data["owner_id"], data["session_id"]) for kind, data in audit
                if kind == "policy.decision"] == [("first", "first"), ("second", "second")]

    asyncio.run(scenario())


@pytest.mark.parametrize("mode", ["timeout", "cancel"])
def test_inflight_provider_releases_resources_before_control_returns(mode):
    async def scenario():
        registry = CapabilityRegistry()
        context = RuntimeContext(session_id="owner")
        reader = registry.register(ScopedReader(timeout=0.1 if mode == "timeout" else None))
        await registry.mount(context)
        task = asyncio.create_task(registry.invoke("fixture.read", {"wait": True}, context=context))
        await asyncio.wait_for(reader.entered.wait(), timeout=3)
        if mode == "cancel":
            task.cancel()
        done, _ = await asyncio.wait({task}, timeout=3)
        assert task in done, "registry did not settle the in-flight read"
        with pytest.raises(asyncio.CancelledError if mode == "cancel" else asyncio.TimeoutError):
            await task
        assert reader.active == 0
        assert await registry.invoke("fixture.read", context=context) == "owner"
        await registry.stop(context)
        assert reader.active == 0 and not reader.mounted

    asyncio.run(scenario())
