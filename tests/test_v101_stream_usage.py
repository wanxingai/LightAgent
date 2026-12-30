"""Offline accounting checks for the native streaming API."""

from types import SimpleNamespace

import pytest

from LightAgent import BudgetLimits, InMemorySessionStore, LightAgent


def chunk(reason=None, *, content=None, tools=None, usage=None):
    delta = SimpleNamespace(content=content, tool_calls=tools)
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta, finish_reason=reason)], usage=usage)


def trailer(count):
    return SimpleNamespace(choices=[], usage={"input_tokens": count, "output_tokens": 2})


def make_agent(*responses, **kwargs):
    agent = LightAgent(model="test", api_key="offline", auto_discover_skills=False,
                       session_store=InMemorySessionStore(), **kwargs)
    replies = iter(responses)
    requests = []

    def create(**params):
        requests.append(params)
        return next(replies)

    agent.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    return agent, requests


def events(agent, name):
    return [event.data for event in agent.get_session().events if event.type == name]


@pytest.mark.parametrize("structured", [False, True])
def test_usage_after_finish_keeps_existing_content_shape(structured):
    stop = chunk("stop", content="hello")
    agent, requests = make_agent([stop, trailer(7)])
    options = {"stream_options": {"include_usage": True}}
    parts = list(agent.run("hi", stream=True, trace=True, session_id="s", metadata=options,
                           **({"result_format": "event"} if structured else {})))

    assert requests[0]["stream_options"] == options["stream_options"]
    assert len(parts) == 1
    assert (parts[0].data if structured else parts[0]) is stop
    usage = {"prompt_tokens": 7, "completion_tokens": 2, "total_tokens": 9}
    assert events(agent, "model.completed")[0]["usage"] == usage
    assert events(agent, "turn.completed")[0]["usage"] == usage
    assert agent.summarize_trace().usage == usage
    assert agent.runtime.budget.usage.tokens == 9


def test_tool_rounds_use_one_report_per_request():
    def echo():
        return "ok"

    echo.tool_info = {"tool_name": "echo", "tool_description": "Echo", "tool_params": []}
    call = SimpleNamespace(index=0, id="call", function=SimpleNamespace(name="echo", arguments="{}"))
    first = [chunk("tool_calls", tools=[call]), trailer(3)]
    second = [chunk(content="answer"), chunk("stop", usage=trailer(6).usage), trailer(6)]
    agent, requests = make_agent(first, second)
    list(agent.run("hello", tools=[echo], stream=True, trace=True, session_id="s"))

    assert len(requests) == 2
    assert all("stream_options" not in request for request in requests)
    assert [e["usage"]["total_tokens"] for e in events(agent, "model.completed")] == [5, 8]
    trace = agent.export_trace()
    assert [e["data"]["usage"]["total_tokens"] for e in trace if e["type"] == "model_request"] == [5, 8]
    assert trace[-1]["data"]["usage"]["total_tokens"] == 13
    assert agent.summarize_trace().usage["total_tokens"] == agent.runtime.budget.usage.tokens == 13


def test_absent_usage_does_not_reuse_previous_run():
    agent, _ = make_agent([chunk("stop", usage=trailer(2).usage)], [chunk("stop", content="ok")])
    for _ in range(2):
        list(agent.run("hi", stream=True, trace=True, session_id="s"))
    assert "usage" not in agent.export_trace()[-1]["data"]
    assert agent.runtime.budget.usage.tokens == 4


def test_usage_only_terminal_and_exhausted_budget():
    agent, _ = make_agent([chunk(content="text"), trailer(7)], budget_limits=BudgetLimits(tokens=5))
    parts = list(agent.run("hi", stream=True, session_id="s"))
    assert str(parts[-1]).startswith("[LA-BUDGET]")
    assert len(events(agent, "budget.exhausted")) == 1
    assert events(agent, "turn.failed")[0]["usage"]["total_tokens"] == 9


def test_interrupted_stream_closes_model_and_turn():
    def interrupted():
        yield chunk(content="partial")
        raise ConnectionError("lost stream")

    agent, requests = make_agent(interrupted())
    list(agent.run("hi", stream=True, session_id="s", max_retry=1))
    assert len(requests) == 1
    assert len(events(agent, "model.failed")) == len(events(agent, "turn.failed")) == 1
    assert not events(agent, "model.completed")


def test_closed_stream_releases_provider_and_finishes_turn():
    closed = []

    def response():
        try:
            yield chunk(content="partial")
            yield chunk("stop")
        finally:
            closed.append(True)

    agent, _ = make_agent(response())
    stream = agent.run("hi", stream=True, session_id="s")
    next(stream)
    stream.close()
    assert closed == [True]
    assert len(events(agent, "model.failed")) == len(events(agent, "turn.failed")) == 1


def test_trailer_transport_failure_does_not_replay_completed_request():
    def response():
        yield chunk("stop", content="done")
        raise ConnectionError("usage unavailable")

    agent, requests = make_agent(response())
    assert len(list(agent.run("hi", stream=True, session_id="s"))) == 1
    assert len(requests) == len(events(agent, "model.completed")) == 1
    assert "usage" not in events(agent, "turn.completed")[0]


def test_budget_exceeded_on_tool_round_prevents_dispatch():
    invoked = []

    def record():
        invoked.append(True)

    record.tool_info = {"tool_name": "record", "tool_description": "Record", "tool_params": []}
    call = SimpleNamespace(index=0, id="call", function=SimpleNamespace(name="record", arguments="{}"))
    agent, requests = make_agent([chunk("tool_calls", tools=[call]), trailer(8)],
                                 budget_limits=BudgetLimits(tokens=3))
    list(agent.run("hi", tools=[record], stream=True, session_id="s"))
    assert not invoked
    assert len(requests) == len(events(agent, "turn.failed")) == 1
