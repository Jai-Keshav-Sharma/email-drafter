from datetime import datetime, timezone

from app.agent import DraftResult
from app.graph import build_graph
from app.outcomes import resolve_draft
from app.schemas import Address, Email, EmailMessage, Tag
from app.templates import template_from_document
from tests.factories import make_config, make_template_doc


class FakeAgent:
    def __init__(self, response: DraftResult | None = None, error: Exception | None = None):
        self.response = response
        self.error = error
        self.prompts: list[str] = []
        self.configs: list[dict] = []

    async def ainvoke(self, inputs: dict, config: dict | None = None) -> dict:
        self.prompts.append(inputs["messages"][0]["content"])
        self.configs.append(config or {})
        if self.error is not None:
            raise self.error
        return {"structured_response": self.response}


class FakeEmbedder:
    def __init__(self, vector: list[float] | None = None, error: Exception | None = None):
        self.vector = vector or [1.0, 0.0]
        self.error = error
        self.queries: list[str] = []

    async def embed_query(self, text: str) -> list[float]:
        self.queries.append(text)
        if self.error is not None:
            raise self.error
        return self.vector


def _email() -> Email:
    return Email(
        mailbox="support@acme.com",
        subject="Where is order 1234?",
        messages=[
            EmailMessage(
                **{
                    "from": Address(name="Daniel", email="daniel@example.com"),
                    "body_text": "Hi, where is my order 1234?",
                }
            )
        ],
    )


def _templates() -> list:
    return [template_from_document(make_template_doc())]


async def test_free_form_runs_agent_without_template():
    agent = FakeAgent(DraftResult(body="Hi Daniel, we are checking on it."))
    config = make_config(mode="free_form")
    graph = build_graph(config, [], agent)
    state = await graph.ainvoke({"email": _email(), "tags": []})

    assert state["outcome"] == "ready"
    assert state.get("template") is None
    assert state["result"].body == "Hi Daniel, we are checking on it."
    assert "Where is order 1234?" in agent.prompts[0]
    assert agent.configs[0]["recursion_limit"] == 14


async def test_template_tags_path_fills_template():
    agent = FakeAgent(
        DraftResult(
            body="Hi Daniel, order 1234 has shipped with UPS.",
            missing_placeholders=[],
        )
    )
    config = make_config()
    graph = build_graph(config, _templates(), agent)
    state = await graph.ainvoke(
        {
            "email": _email(),
            "tags": [Tag(tag="product_issue", confidence=0.95)],
        }
    )

    assert state["outcome"] == "ready"
    assert state["template"].template_id == "order_status_reply"
    assert "{{customer_name}}" in agent.prompts[0]
    assert "product_issue" in agent.prompts[0]


async def test_reported_missing_placeholder_is_unfilled():
    agent = FakeAgent(
        DraftResult(
            body="Hi Daniel, {{order_status}}",
            missing_placeholders=["order_status"],
        )
    )
    config = make_config()
    graph = build_graph(config, _templates(), agent)
    state = await graph.ainvoke(
        {
            "email": _email(),
            "tags": [Tag(tag="product_issue", confidence=0.95)],
        }
    )

    assert state["outcome"] == "unfilled_placeholders"
    assert state["missing_placeholders"] == ["order_status"]


async def test_leftover_placeholder_in_body_is_unfilled():
    agent = FakeAgent(DraftResult(body="Hi {{customer_name}}, order shipped."))
    config = make_config()
    graph = build_graph(config, _templates(), agent)
    state = await graph.ainvoke(
        {
            "email": _email(),
            "tags": [Tag(tag="product_issue", confidence=0.95)],
        }
    )

    assert state["outcome"] == "unfilled_placeholders"
    assert state["missing_placeholders"] == ["customer_name"]


async def test_no_matching_tag_skips_agent():
    agent = FakeAgent(DraftResult(body="unused"))
    config = make_config()
    graph = build_graph(config, _templates(), agent)
    state = await graph.ainvoke(
        {"email": _email(), "tags": [Tag(tag="payment_issue", confidence=0.9)]}
    )

    assert state["outcome"] == "no_match"
    assert state["template"] is None
    assert agent.prompts == []


async def test_agent_error_becomes_llm_error():
    agent = FakeAgent(error=RuntimeError("provider down"))
    config = make_config()
    graph = build_graph(config, _templates(), agent)
    state = await graph.ainvoke(
        {
            "email": _email(),
            "tags": [Tag(tag="product_issue", confidence=0.95)],
        }
    )

    assert state["outcome"] == "llm_error"
    assert "provider down" in state["error"]


async def test_similarity_matching_embeds_subject_and_latest_inbound():
    embedder = FakeEmbedder([1.0, 0.0])
    agent = FakeAgent(DraftResult(body="Hi Daniel, order 1234 has shipped."))
    config = make_config(
        template_matching={"method": "similarity", "similarity_threshold": 0.8}
    )
    graph = build_graph(config, _templates(), agent, embedder)
    state = await graph.ainvoke(
        {"email": _email(), "tags": [Tag(tag="other", confidence=0.9)]}
    )

    assert state["outcome"] == "ready"
    assert embedder.queries == [
        "Subject: Where is order 1234?\n\nHi, where is my order 1234?"
    ]


async def test_embedding_error_becomes_llm_error():
    embedder = FakeEmbedder(error=RuntimeError("embedding down"))
    agent = FakeAgent(DraftResult(body="unused"))
    config = make_config(
        template_matching={"method": "similarity", "similarity_threshold": 0.8}
    )
    graph = build_graph(config, _templates(), agent, embedder)
    state = await graph.ainvoke({"email": _email(), "tags": []})

    assert state["outcome"] == "llm_error"
    assert "Embedding failed" in state["error"]
    assert agent.prompts == []

async def test_tag_match_any_template_resolves_to_delivery_action():
    template = template_from_document(
        make_template_doc(
            "billing_reply",
            tags=["product_issue", "billing_issue"],
            match="any",
            body="Hi {{customer_name}}, billing answer.",
        )
    )
    agent = FakeAgent(DraftResult(body="Hi Daniel, billing answer."))
    config = make_config(delivery="send")
    graph = build_graph(config, [template], agent)

    state = await graph.ainvoke(
        {
            "email": _email(),
            "tags": [Tag(tag="billing_issue", confidence=0.9)],
        }
    )
    resolved = resolve_draft(config, "run-1", state)

    assert state["outcome"] == "ready"
    assert resolved.failed is False
    assert resolved.response.mode == "template"
    assert resolved.response.template_id == "billing_reply"
    assert resolved.response.action == "send"
    assert resolved.response.format == "text"
    assert resolved.response.body == "Hi Daniel, billing answer."


async def test_unrelated_tag_email_gets_configured_fallback_message():
    fallback_message = "Thanks for reaching out. Our team will reply shortly."
    config = make_config(fallback={"message": fallback_message})
    agent = FakeAgent(DraftResult(body="must not be generated"))
    graph = build_graph(config, _templates(), agent)

    state = await graph.ainvoke(
        {
            "email": _email(),
            "tags": [Tag(tag="unrelated_topic", confidence=0.99)],
        }
    )
    resolved = resolve_draft(config, "run-2", state)

    assert state["outcome"] == "no_match"
    assert agent.prompts == []
    assert resolved.failed is False
    assert resolved.response.action == "draft"
    assert resolved.response.mode == "fallback"
    assert resolved.response.format == "text"
    assert resolved.response.template_id is None
    assert resolved.response.body == fallback_message
    assert resolved.response.fallback_reason == "no_match"
    assert resolved.response.missing_placeholders == []


async def test_unrelated_tag_email_returns_none_when_no_match_fallback_disabled():
    config = make_config(
        fallback={"message": "Fallback text", "on_no_match": False}
    )
    agent = FakeAgent(DraftResult(body="must not be generated"))
    graph = build_graph(config, _templates(), agent)

    state = await graph.ainvoke(
        {"email": _email(), "tags": [Tag(tag="unrelated_topic", confidence=0.99)]}
    )
    resolved = resolve_draft(config, "run-3", state)

    assert agent.prompts == []
    assert resolved.failed is False
    assert resolved.response.action == "none"
    assert resolved.response.mode == "none"
    assert resolved.response.format == "text"
    assert resolved.response.body is None
    assert resolved.response.template_id is None
    assert resolved.response.fallback_reason is None


async def test_unrelated_tag_email_returns_none_when_fallback_block_absent():
    config = make_config()
    agent = FakeAgent(DraftResult(body="must not be generated"))
    graph = build_graph(config, _templates(), agent)

    state = await graph.ainvoke(
        {"email": _email(), "tags": [Tag(tag="unrelated_topic", confidence=0.99)]}
    )
    resolved = resolve_draft(config, "run-4", state)

    assert resolved.failed is False
    assert resolved.response.action == "none"
    assert resolved.response.mode == "none"
    assert resolved.response.body is None
    assert resolved.response.fallback_reason is None


async def test_similarity_match_resolves_template_and_send_action():
    embedder = FakeEmbedder([1.0, 0.0])
    agent = FakeAgent(DraftResult(body="Hi Daniel, order 1234 shipped."))
    config = make_config(
        delivery="send",
        template_matching={"method": "similarity", "similarity_threshold": 0.8},
    )
    graph = build_graph(config, _templates(), agent, embedder)

    state = await graph.ainvoke(
        {"email": _email(), "tags": [Tag(tag="unrelated", confidence=0.9)]}
    )
    resolved = resolve_draft(config, "run-5", state)

    assert state["outcome"] == "ready"
    assert resolved.failed is False
    assert resolved.response.action == "send"
    assert resolved.response.mode == "template"
    assert resolved.response.template_id == "order_status_reply"
    assert resolved.response.body == "Hi Daniel, order 1234 shipped."
    assert embedder.queries == [
        "Subject: Where is order 1234?\n\nHi, where is my order 1234?"
    ]


async def test_unrelated_email_below_similarity_threshold_gets_fallback():
    fallback_message = "Thanks for reaching out. Our team will reply shortly."
    embedder = FakeEmbedder([0.0, 1.0])
    agent = FakeAgent(DraftResult(body="unused"))
    config = make_config(
        template_matching={"method": "similarity", "similarity_threshold": 0.8},
        fallback={"message": fallback_message},
    )
    graph = build_graph(config, _templates(), agent, embedder)

    state = await graph.ainvoke({"email": _email(), "tags": []})
    resolved = resolve_draft(config, "run-6", state)

    assert state["outcome"] == "no_match"
    assert agent.prompts == []
    assert resolved.failed is False
    assert resolved.response.mode == "fallback"
    assert resolved.response.action == "draft"
    assert resolved.response.body == fallback_message
    assert resolved.response.fallback_reason == "no_match"


async def test_similarity_exactly_at_threshold_matches():
    embedder = FakeEmbedder([1.0, 0.0])
    agent = FakeAgent(DraftResult(body="Hi Daniel, order shipped."))
    config = make_config(
        fallback={"message": "Fallback"},
        template_matching={"method": "similarity", "similarity_threshold": 1.0},
    )
    graph = build_graph(config, _templates(), agent, embedder)

    state = await graph.ainvoke({"email": _email(), "tags": []})

    assert state["outcome"] == "ready"
    assert state["template"].template_id == "order_status_reply"


async def test_similarity_embedding_failure_uses_fallback_when_enabled():
    embedder = FakeEmbedder(error=RuntimeError("embedding down"))
    agent = FakeAgent(DraftResult(body="unused"))
    config = make_config(
        fallback={"message": "Fallback message"},
        template_matching={"method": "similarity", "similarity_threshold": 0.8},
    )
    graph = build_graph(config, _templates(), agent, embedder)

    state = await graph.ainvoke({"email": _email(), "tags": []})
    resolved = resolve_draft(config, "run-7", state)

    assert state["outcome"] == "llm_error"
    assert resolved.failed is False
    assert resolved.response.mode == "fallback"
    assert resolved.response.fallback_reason == "llm_error"
    assert resolved.response.body == "Fallback message"
    assert "embedding down" in state["error"]


async def test_similarity_embedding_failure_fails_when_llm_fallback_disabled():
    embedder = FakeEmbedder(error=RuntimeError("embedding down"))
    agent = FakeAgent(DraftResult(body="unused"))
    config = make_config(
        fallback={"message": "Fallback message", "on_llm_error": False},
        template_matching={"method": "similarity", "similarity_threshold": 0.8},
    )
    graph = build_graph(config, _templates(), agent, embedder)

    state = await graph.ainvoke({"email": _email(), "tags": []})
    resolved = resolve_draft(config, "run-8", state)

    assert resolved.failed is True
    assert resolved.response is None
    assert "embedding down" in resolved.error


async def test_unfilled_placeholders_follow_fallback_policy():
    html_template = template_from_document(
        make_template_doc(
            format="html",
            body="<p>Hi {{customer_name}}, {{order_status}}</p>",
        )
    )
    agent = FakeAgent(
        DraftResult(
            body="<p>Hi Daniel, {{order_status}}</p>",
            missing_placeholders=["order_status"],
        )
    )
    enabled_config = make_config(
        delivery="send", fallback={"message": "We will follow up shortly."}
    )
    graph = build_graph(enabled_config, [html_template], agent)
    state = await graph.ainvoke(
        {
            "email": _email(),
            "tags": [Tag(tag="product_issue", confidence=0.95)],
        }
    )
    resolved = resolve_draft(enabled_config, "run-9", state)

    assert state["outcome"] == "unfilled_placeholders"
    assert state["missing_placeholders"] == ["order_status"]
    assert resolved.failed is False
    assert resolved.response.action == "send"
    assert resolved.response.mode == "fallback"
    assert resolved.response.format == "text"
    assert resolved.response.template_id is None
    assert resolved.response.fallback_reason == "unfilled_placeholders"
    assert resolved.response.missing_placeholders == ["order_status"]

    disabled_config = make_config()
    graph = build_graph(disabled_config, [html_template], agent)
    failed_state = await graph.ainvoke(
        {
            "email": _email(),
            "tags": [Tag(tag="product_issue", confidence=0.95)],
        }
    )
    failed = resolve_draft(disabled_config, "run-10", failed_state)

    assert failed.failed is True
    assert failed.response is None
    assert failed.missing_placeholders == ["order_status"]
    assert "order_status" in failed.error


async def test_reported_and_leftover_placeholders_are_combined_and_sorted():
    template = template_from_document(
        make_template_doc(
            body="Hi {{customer_name}}, {{order_status}}, {{ticket_id}}."
        )
    )
    agent = FakeAgent(
        DraftResult(
            body="Hi {{order_status}}, {{customer_name}}.",
            missing_placeholders=["customer_name"],
        )
    )
    config = make_config()
    graph = build_graph(config, [template], agent)

    state = await graph.ainvoke(
        {
            "email": _email(),
            "tags": [Tag(tag="product_issue", confidence=0.95)],
        }
    )

    assert state["outcome"] == "unfilled_placeholders"
    assert state["missing_placeholders"] == ["customer_name", "order_status"]


async def test_agent_error_follows_fallback_flags_end_to_end():
    agent = FakeAgent(error=RuntimeError("provider down"))
    enabled_config = make_config(fallback={"message": "Fallback message"})
    graph = build_graph(enabled_config, _templates(), agent)
    state = await graph.ainvoke(
        {
            "email": _email(),
            "tags": [Tag(tag="product_issue", confidence=0.95)],
        }
    )
    resolved = resolve_draft(enabled_config, "run-11", state)

    assert state["outcome"] == "llm_error"
    assert resolved.failed is False
    assert resolved.response.mode == "fallback"
    assert resolved.response.fallback_reason == "llm_error"
    assert resolved.response.body == "Fallback message"
    assert resolved.response.missing_placeholders == []

    disabled_config = make_config(
        fallback={"message": "Fallback message", "on_llm_error": False}
    )
    graph = build_graph(disabled_config, _templates(), agent)
    failed_state = await graph.ainvoke(
        {
            "email": _email(),
            "tags": [Tag(tag="product_issue", confidence=0.95)],
        }
    )
    failed = resolve_draft(disabled_config, "run-12", failed_state)

    assert failed.failed is True
    assert failed.response is None
    assert "provider down" in failed.error


async def test_free_form_agent_error_follows_fallback_policy():
    agent = FakeAgent(error=RuntimeError("provider down"))
    enabled_config = make_config(
        mode="free_form", delivery="send", fallback={"message": "Fallback"}
    )
    graph = build_graph(enabled_config, [], agent)
    state = await graph.ainvoke({"email": _email(), "tags": []})
    resolved = resolve_draft(enabled_config, "run-13", state)

    assert resolved.failed is False
    assert resolved.response.action == "send"
    assert resolved.response.mode == "fallback"
    assert resolved.response.fallback_reason == "llm_error"
    assert resolved.response.body == "Fallback"

    disabled_config = make_config(mode="free_form")
    graph = build_graph(disabled_config, [], agent)
    failed_state = await graph.ainvoke({"email": _email(), "tags": []})
    failed = resolve_draft(disabled_config, "run-14", failed_state)

    assert failed.failed is True
    assert failed.response is None
    assert "provider down" in failed.error

