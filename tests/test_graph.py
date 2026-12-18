from datetime import datetime, timezone

from app.agent import DraftResult
from app.graph import build_graph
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
