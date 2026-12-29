import threading

import pytest

from LightAgent.cancellation import CancellationToken


@pytest.mark.parametrize("depth", [1, 2])
def test_unbounded_child_wait_returns_when_ancestor_is_cancelled(depth):
    parent = CancellationToken()
    child = parent
    for _ in range(depth):
        child = child.child()

    started = threading.Event()
    result = []

    def wait_for_cancel():
        started.set()
        result.append(child.wait())

    thread = threading.Thread(target=wait_for_cancel, daemon=True)
    thread.start()
    try:
        assert started.wait(1)
        parent.cancel("stop")
        thread.join(1)
        assert not thread.is_alive()
        assert result == [True]
        assert child.reason == "stop"
    finally:
        child.cancel()
        thread.join(1)


def test_timed_child_wait_returns_before_deadline_on_parent_cancel():
    parent = CancellationToken()
    child = parent.child()
    result = []

    thread = threading.Thread(target=lambda: result.append(child.wait(3)), daemon=True)
    thread.start()
    try:
        parent.cancel()
        thread.join(1)
        assert not thread.is_alive()
        assert result == [True]
    finally:
        child.cancel()
        thread.join(1)


def test_child_wait_timeout_and_direct_cancellation():
    parent = CancellationToken()
    child = parent.child()

    assert child.wait(0) is False
    assert child.wait(0.02) is False

    child.cancel("child stop")
    assert child.wait() is True
    assert child.reason == "child stop"
    assert parent.cancelled is False

    later = parent.child()
    parent.cancel("parent stop")
    assert later.wait(0) is True
    assert parent.child().wait() is True
