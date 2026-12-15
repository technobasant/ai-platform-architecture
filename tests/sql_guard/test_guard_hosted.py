"""AnthropicClient against a stub client object. No network, no key, no SDK needed."""

import asyncio
from types import SimpleNamespace as NS

import pytest
from fastapi.testclient import TestClient
from sql_guard.app import create_app
from sql_guard.clients import AnthropicClient, Completion, ModelError
from sql_guard.config import Config
from sqlgen.common import load_ddl
from sqlgen.prompt import zero_shot
from test_app import FakeTrino, ask


class StubMessages:
    def __init__(self, reply=None, error=None):
        self.reply, self.error, self.kwargs = reply, error, []

    async def create(self, **kw):
        self.kwargs.append(kw)
        if self.error:
            raise self.error
        return self.reply


def stub(text="```sql\nSELECT COUNT(*) FROM orders\n```", error=None):
    reply = NS(
        content=[NS(type="thinking", thinking="hidden"), NS(type="text", text=text)],
        usage=NS(input_tokens=10, output_tokens=5, cache_read_input_tokens=3, cache_creation_input_tokens=2),
        stop_reason="end_turn",
    )
    return NS(messages=StubMessages(reply, error), api_key="sk-ant-stub")


def test_complete_maps_request_and_response():
    s = stub()
    c = AnthropicClient("claude-haiku-5-5", 60, 16000, "high", client=s)
    msgs = zero_shot({"ddl": "CREATE TABLE orders (o_orderkey bigint)", "question": "How many orders?"}) + [
        {"role": "assistant", "content": "x"},
        {"role": "user", "content": "again"},
    ]
    out = asyncio.run(c.complete(msgs))
    assert out == Completion(
        "```sql\nSELECT COUNT(*) FROM orders\n```", 5, 15, "end_turn"
    )  # prompt = input + cache read + cache write
    kw = s.messages.kwargs[0]
    assert (
        kw["model"] == "claude-haiku-5-5"
        and kw["max_tokens"] == 16000
        and kw["output_config"] == {"effort": "high"}
    )
    assert kw["system"] == msgs[0]["content"] and [m["role"] for m in kw["messages"]] == [
        "user",
        "assistant",
        "user",
    ]
    assert not {"temperature", "top_p", "top_k", "seed", "stream"} & set(
        kw
    )  # hosted models reject sampling parameters


def test_no_system_message_means_no_system_argument():
    s = stub()
    asyncio.run(AnthropicClient("m", 5, 10, client=s).complete([{"role": "user", "content": "hi"}]))
    assert "system" not in s.messages.kwargs[0] and s.messages.kwargs[0]["output_config"] == {
        "effort": "high"
    }


class APITimeoutError(Exception):
    pass


class StatusError(Exception):
    status_code = 529


@pytest.mark.parametrize(
    "err,expect",
    [
        (APITimeoutError("sk-ant-secret"), "timed out"),
        (StatusError("sk-ant-secret"), "HTTP 529"),
        (RuntimeError("sk-ant-secret"), "unreachable (RuntimeError)"),
    ],
)
def test_errors_become_model_errors_without_leaking_details(err, expect):
    c = AnthropicClient("m", 5, 10, client=stub(error=err))
    with pytest.raises(ModelError) as e:
        asyncio.run(c.complete([{"role": "user", "content": "hi"}]))
    assert expect in str(e.value) and "sk-ant" not in str(e.value)


def test_unexpected_response_is_a_model_error():
    s = NS(messages=StubMessages(NS(content=None, usage=None, stop_reason=None)), api_key="k")
    with pytest.raises(ModelError, match="unexpected"):
        asyncio.run(AnthropicClient("m", 5, 10, client=s).complete([{"role": "user", "content": "hi"}]))


def test_healthy_makes_no_call_and_needs_a_credential():
    s = stub()
    assert asyncio.run(AnthropicClient("m", 5, 10, client=s).healthy()) is True and s.messages.kwargs == []
    assert (
        asyncio.run(
            AnthropicClient("m", 5, 10, client=NS(messages=None, api_key=None, auth_token=None)).healthy()
        )
        is False
    )


def test_guard_runs_on_the_hosted_backend_with_a_stub():
    llm = AnthropicClient("claude-haiku-5-5", 60, 16000, "high", client=stub())
    cfg = Config(backend="anthropic", model_name="claude-haiku-5-5", effort="high")
    c = TestClient(create_app(cfg, llm=llm, trino=FakeTrino(), ddl=load_ddl()))
    j = ask(c).json()
    assert j["outcome"] == "ok" and j["tokens"] == {"prompt": 15, "completion": 5}
    assert 'backend="anthropic"' in c.get("/metrics").text and c.get("/readyz").status_code == 200


def test_importing_the_guard_does_not_need_the_sdk():
    try:
        import anthropic  # noqa: F401
    except ImportError:
        with pytest.raises(RuntimeError, match=r"anthropic==2\.20\.0"):
            AnthropicClient("m", 5, 10)
    else:
        pytest.skip("the anthropic package is installed here; the lazy import cannot be shown to fail")
