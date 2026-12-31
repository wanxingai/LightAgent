"""A tool that ran must not be reported as failed because of its return value."""
import asyncio
import json
from datetime import datetime
from decimal import Decimal
from uuid import UUID

import pytest

from LightAgent import AsyncToolDispatcher


def dispatch(result):
    calls = []

    def create_order():
        calls.append("ran")
        return result

    dispatcher = AsyncToolDispatcher({"create_order": create_order})
    output = asyncio.run(dispatcher.dispatch("create_order", {}))
    assert calls == ["ran"]
    return output


def test_values_without_a_json_type_are_written_as_strings():
    output = dispatch({
        "id": UUID(int=1),
        "created_at": datetime(2026, 1, 2, 3, 4),
        "items": [{"name": "茶", "price": Decimal("1.50")}],
    })

    assert json.loads(output) == {
        "id": "00000000-0000-0000-0000-000000000001",
        "created_at": "2026-01-02 03:04:00",
        "items": [{"name": "茶", "price": "1.50"}],
    }


@pytest.mark.parametrize("result", [{("a", 1): 2}, [{("a", 1): 2}]])
def test_results_json_cannot_represent_fall_back_to_text(result):
    assert dispatch(result) == str(result)


def test_json_results_are_unchanged():
    result = {"text": "茶", "n": [1, 2.5, None, True]}
    assert dispatch(result) == json.dumps(result, ensure_ascii=False)
