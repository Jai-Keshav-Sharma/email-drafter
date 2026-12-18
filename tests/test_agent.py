import asyncio

import pytest
from pydantic import ValidationError

from app import agent as agent_module
from app.agent import AgentError, DraftResult, make_agent, run_agent
from app.tenant_config import TenantConfig
from tests.factories import config_dict, make_config


class RecordingAgent:
    def __init__(self, response: DraftResult | None = None, error: Exception | None = None):
        self.response = response
        self.error = error
        self.messages: list[dict] = []
        self.configs: list[dict] = []

    async def ainvoke(self, inputs: dict, config: dict | None = None) -> dict:
        self.messages = inputs["messages"]
        self.configs.append(config or {})
        if self.error is not None:
            raise self.error
        return {"structured_response": self.response}


def test_draft_result_rejects_blank_or_empty_body():
    with pytest.raises(ValidationError):
        DraftResult(body="")
    with pytest.raises(ValidationError):
        DraftResult(body="   \n\t")


def test_draft_result_normalizes_and_deduplicates_missing_placeholders():
    result = DraftResult(
        body="Hi",
        missing_placeholders=[
            " {{order_id}} ",
            "order_id",
            "{customer_name}",
            "",
            "   ",
        ],
    )
    assert result.missing_placeholders == ["order_id", "customer_name"]


@pytest.mark.parametrize("rounds", [1, 2, 5, 10])
async def test_run_agent_maps_tool_rounds_to_recursion_limit(rounds):
    agent = RecordingAgent(DraftResult(body="Reply body"))

    result = await run_agent(agent, "Draft a reply", rounds)

    assert result.body == "Reply body"
    assert agent.messages == [{"role": "user", "content": "Draft a reply"}]
    assert agent.configs == [{"recursion_limit": 2 * rounds + 4}]


async def test_run_agent_wraps_agent_exception_as_agent_error():
    agent = RecordingAgent(error=RuntimeError("provider failure"))

    with pytest.raises(AgentError, match="RuntimeError: provider failure"):
        await run_agent(agent, "prompt", 5)


async def test_run_agent_rejects_missing_structured_response():
    agent = RecordingAgent(response=None)

    with pytest.raises(AgentError, match="structured draft"):
        await run_agent(agent, "prompt", 5)


async def test_run_agent_rejects_wrong_structured_response_type(monkeypatch):
    class WrongResponseAgent:
        async def ainvoke(self, inputs, config=None):
            return {"structured_response": {"body": "plain dict"}}

    with pytest.raises(AgentError, match="structured draft"):
        await run_agent(WrongResponseAgent(), "prompt", 5)


async def test_run_agent_times_out(monkeypatch):
    monkeypatch.setattr(agent_module, "AGENT_TIMEOUT_SECONDS", 0.01)

    class SlowAgent:
        async def ainvoke(self, inputs, config=None):
            await asyncio.sleep(1)
            return {"structured_response": DraftResult(body="late")}

    with pytest.raises(AgentError, match="TimeoutError"):
        await run_agent(SlowAgent(), "prompt", 5)


@pytest.mark.parametrize(
    ("provider", "expected_provider"),
    [
        ("gemini", "google_genai"),
        ("openai", "openai"),
        ("anthropic", "anthropic"),
    ],
)
def test_make_agent_maps_providers_and_passes_tools(
    monkeypatch, provider, expected_provider
):
    data = config_dict()
    data["drafting"] = {"provider": provider, "model": "example-model"}
    config = TenantConfig.model_validate(data)
    init_calls: list[dict] = []
    create_calls: list[dict] = []
    model_sentinel = object()
    agent_sentinel = object()

    def fake_init_chat_model(**kwargs):
        init_calls.append(kwargs)
        return model_sentinel

    def fake_create_agent(**kwargs):
        create_calls.append(kwargs)
        return agent_sentinel

    monkeypatch.setattr(agent_module, "_api_key", lambda name: f"key-for-{name}")
    monkeypatch.setattr(agent_module, "init_chat_model", fake_init_chat_model)
    monkeypatch.setattr(agent_module, "create_agent", fake_create_agent)
    tools = [object()]

    result = make_agent(config, tools)

    assert result is agent_sentinel
    assert init_calls == [
        {
            "model": "example-model",
            "model_provider": expected_provider,
            "api_key": f"key-for-{provider}",
            "max_retries": agent_module.MAX_RETRIES,
        }
    ]
    assert create_calls[0]["model"] is model_sentinel
    assert create_calls[0]["tools"] is tools
    assert create_calls[0]["response_format"] is DraftResult
    assert "Acme support assistant" in create_calls[0]["system_prompt"]


def test_api_key_lookup_rejects_missing_provider_key(monkeypatch):
    monkeypatch.setattr(agent_module.settings, "gemini_api_key", None)
    with pytest.raises(ValueError, match="No API key configured"):
        agent_module._api_key("gemini")
