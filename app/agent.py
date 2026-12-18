import asyncio

from langchain.agents import create_agent
from langchain.chat_models import init_chat_model
from langchain_core.tools import BaseTool
from langgraph.graph.state import CompiledStateGraph
from pydantic import BaseModel, Field, field_validator

from app.prompts import build_system_prompt
from app.settings import settings
from app.tenant_config import TenantConfig

MODEL_PROVIDERS = {
    "openai": "openai",
    "anthropic": "anthropic",
    "gemini": "google_genai",
}
MAX_RETRIES = 2
AGENT_TIMEOUT_SECONDS = 120.0


class AgentError(RuntimeError):
    """The drafting agent failed to produce a valid structured draft."""


class DraftResult(BaseModel):
    body: str = Field(min_length=1)
    missing_placeholders: list[str] = []

    @field_validator("body")
    @classmethod
    def body_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("body must not be blank")
        return value

    @field_validator("missing_placeholders")
    @classmethod
    def normalize_missing(cls, values: list[str]) -> list[str]:
        names = []
        for value in values:
            name = value.strip().strip("{}").strip()
            if name:
                names.append(name)
        return list(dict.fromkeys(names))


def _api_key(provider: str) -> str:
    keys = {
        "openai": settings.openai_api_key,
        "anthropic": settings.anthropic_api_key,
        "gemini": settings.gemini_api_key,
    }
    key = keys[provider]
    if not key:
        raise ValueError(f"No API key configured for provider {provider!r}")
    return key


def make_agent(config: TenantConfig, tools: list[BaseTool]) -> CompiledStateGraph:
    """Compile the tenant's tool-using drafting agent once."""
    if config.drafting.provider not in MODEL_PROVIDERS:
        raise ValueError(
            f"Unsupported LLM provider: {config.drafting.provider!r}"
        )

    model = init_chat_model(
        model=config.drafting.model,
        model_provider=MODEL_PROVIDERS[config.drafting.provider],
        api_key=_api_key(config.drafting.provider),
        max_retries=MAX_RETRIES,
    )
    return create_agent(
        model=model,
        tools=tools,
        system_prompt=build_system_prompt(config.instructions),
        response_format=DraftResult,
    )


async def run_agent(
    agent: CompiledStateGraph, user_prompt: str, max_tool_rounds: int
) -> DraftResult:
    """Run one agent turn bounded by tool rounds and a wall-clock timeout."""
    # Each tool round is two graph steps (model + tools); add room for the
    # initial call and the final structured response.
    recursion_limit = 2 * max_tool_rounds + 4
    try:
        state = await asyncio.wait_for(
            agent.ainvoke(
                {"messages": [{"role": "user", "content": user_prompt}]},
                config={"recursion_limit": recursion_limit},
            ),
            AGENT_TIMEOUT_SECONDS,
        )
    except Exception as exc:
        raise AgentError(f"{type(exc).__name__}: {exc}") from exc

    result = state.get("structured_response")
    if not isinstance(result, DraftResult):
        raise AgentError("Agent did not return a structured draft")
    return result
