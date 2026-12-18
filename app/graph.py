from dataclasses import dataclass
from typing import Literal, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from app.agent import AgentError, DraftResult, make_agent, run_agent
from app.embeddings import Embedder
from app.prompts import build_free_form_prompt, build_template_prompt
from app.schemas import Email, Tag
from app.templates import (
    Template,
    find_unfilled_placeholders,
    incoming_similarity_text,
    select_template_by_similarity,
    select_template_by_tags,
)
from app.tenant_config import TenantConfig
from app.tools.runtime import build_tools


class DraftState(TypedDict, total=False):
    email: Email
    tags: list[Tag]
    template: Template | None
    result: DraftResult | None
    outcome: str
    error: str | None
    missing_placeholders: list[str]


@dataclass(frozen=True)
class TenantRuntime:
    namespace: str
    config: TenantConfig
    templates: list[Template]
    graph: CompiledStateGraph


def build_graph(
    config: TenantConfig,
    templates: list[Template],
    agent: CompiledStateGraph,
    embedder: Embedder | None = None,
) -> CompiledStateGraph:
    """Compile the tenant pipeline: route -> template match -> agent -> output."""
    response = config.response

    def route(state: DraftState) -> Literal["match_template", "generate_free_form"]:
        if response.mode == "free_form":
            return "generate_free_form"
        return "match_template"

    async def match_template(state: DraftState) -> dict:
        if response.template_matching.method == "tags":
            selected = select_template_by_tags(
                templates, {tag.tag for tag in state.get("tags", [])}
            )
        else:
            assert embedder is not None
            try:
                query = incoming_similarity_text(state["email"])
                vector = await embedder.embed_query(query)
            except Exception as exc:
                return {
                    "outcome": "llm_error",
                    "error": f"Embedding failed: {type(exc).__name__}: {exc}",
                }
            selected = select_template_by_similarity(
                templates,
                vector,
                response.template_matching.similarity_threshold,
            )

        if selected is None:
            return {"template": None, "outcome": "no_match", "error": None}
        return {"template": selected}

    async def generate_free_form(state: DraftState) -> dict:
        tags = state.get("tags", [])
        prompt = build_free_form_prompt(state["email"], tags)
        try:
            result = await run_agent(agent, prompt, response.max_tool_rounds)
        except AgentError as exc:
            return {"outcome": "llm_error", "error": str(exc)}
        return {
            "result": result,
            "outcome": "ready",
            "error": None,
            "missing_placeholders": [],
        }

    async def fill_template(state: DraftState) -> dict:
        template = state["template"]
        assert template is not None
        tags = state.get("tags", [])
        prompt = build_template_prompt(state["email"], tags, template)
        try:
            result = await run_agent(agent, prompt, response.max_tool_rounds)
        except AgentError as exc:
            return {"outcome": "llm_error", "error": str(exc)}

        missing = find_unfilled_placeholders(
            template.body, result.missing_placeholders, result.body
        )
        if missing:
            return {
                "result": result,
                "outcome": "unfilled_placeholders",
                "error": "Unfilled placeholders: " + ", ".join(missing),
                "missing_placeholders": missing,
            }
        return {
            "result": result,
            "outcome": "ready",
            "error": None,
            "missing_placeholders": [],
        }

    def after_match(state: DraftState) -> Literal["fill_template", "end"]:
        if state.get("template") is not None:
            return "fill_template"
        return "end"

    builder = StateGraph(DraftState)
    builder.add_node("match_template", match_template)
    builder.add_node("generate_free_form", generate_free_form)
    builder.add_node("fill_template", fill_template)
    builder.add_conditional_edges(
        START,
        route,
        {
            "match_template": "match_template",
            "generate_free_form": "generate_free_form",
        },
    )
    builder.add_conditional_edges(
        "match_template",
        after_match,
        {"fill_template": "fill_template", "end": END},
    )
    builder.add_edge("generate_free_form", END)
    builder.add_edge("fill_template", END)
    return builder.compile()


def build_runtime(
    config: TenantConfig,
    templates: list[Template],
    tool_entries: list[dict],
) -> TenantRuntime:
    """Build the cached runtime for one tenant."""
    tools = build_tools(tool_entries)
    agent = make_agent(config, tools)

    embedder = None
    if (
        config.response.mode == "template"
        and config.response.template_matching.method == "similarity"
    ):
        embedder = Embedder(config.embedding)

    graph = build_graph(config, templates, agent, embedder)
    return TenantRuntime(
        namespace=config.namespace,
        config=config,
        templates=list(templates),
        graph=graph,
    )
