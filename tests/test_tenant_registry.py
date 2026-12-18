from copy import deepcopy
from types import SimpleNamespace

import pytest

from app import tenant_registry as registry_module
from app.tenant_registry import (
    BuildResult,
    EmbeddingFailedError,
    TenantNotFoundError,
    TenantRegistry,
)
from tests.factories import make_config, make_template_doc
from tests.fake_db import FakeCollection


class FakeEmbedder:
    def __init__(self):
        self.calls: list[list[str]] = []
        self.error: Exception | None = None
        self.override: list[list[float]] | None = None

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        self.calls.append(list(texts))
        if self.error is not None:
            raise self.error
        if self.override is not None:
            return self.override
        return [
            [float(len(text)), float(index + 1)]
            for index, text in enumerate(texts)
        ]


def _stored_template_doc(
    template_id: str,
    scenario: str,
    *,
    embedded_scenario: str | None = None,
    embedding: list[float] | None = None,
    embedding_model: str | None = "gemini-embedding-2",
) -> dict:
    document = {
        **make_template_doc(template_id),
        "scenario": scenario,
        "embedding_model": embedding_model,
        "embedded_scenario": (
            embedded_scenario if embedded_scenario is not None else scenario
        ),
    }
    document.pop("embedding", None)
    if embedding is not None:
        document["embedding"] = embedding
    if embedding_model is None:
        document.pop("embedding_model", None)
    return document


@pytest.fixture
def env(monkeypatch):
    tenants = FakeCollection()
    templates = FakeCollection()
    tools = FakeCollection()
    embedder = FakeEmbedder()
    build_state = {"fail": False, "calls": []}

    def fake_build_runtime(config, templates, tool_entries):
        build_state["calls"].append(
            {
                "namespace": config.namespace,
                "config": config,
                "templates": list(templates),
                "tools": list(tool_entries),
            }
        )
        if build_state["fail"]:
            raise RuntimeError("build exploded")
        return SimpleNamespace(build_number=len(build_state["calls"]))

    monkeypatch.setattr(registry_module, "tenants_collection", tenants)
    monkeypatch.setattr(registry_module, "templates_collection", templates)
    monkeypatch.setattr(registry_module, "tools_collection", tools)
    monkeypatch.setattr(registry_module, "Embedder", lambda config: embedder)
    monkeypatch.setattr(registry_module, "build_runtime", fake_build_runtime)
    registry = TenantRegistry()
    return SimpleNamespace(
        registry=registry,
        tenants=tenants,
        templates=templates,
        tools=tools,
        embedder=embedder,
        build_state=build_state,
    )


async def test_upsert_embeds_templates_stores_docs_and_caches(env):
    await env.tools.insert_many(
        [
            {
                "namespace": "acme-ecom",
                "name": "enabled_tool",
                "enabled": True,
            },
            {
                "namespace": "acme-ecom",
                "name": "disabled_tool",
                "enabled": False,
            },
            {
                "namespace": "other",
                "name": "other_tool",
                "enabled": True,
            },
        ]
    )
    config = make_config()

    result = await env.registry.upsert_tenant(config)

    assert result == BuildResult(
        namespace="acme-ecom",
        config_version=1,
        status="loaded",
        error=None,
    )
    assert env.embedder.calls == [[config.templates[0].scenario]]

    tenant_doc = await env.tenants.find_one({"namespace": "acme-ecom"})
    assert tenant_doc["config_version"] == 1
    assert tenant_doc["status"] == "loaded"
    assert tenant_doc["error"] is None
    assert tenant_doc["config"]["namespace"] == "acme-ecom"

    template_docs = env.templates.documents
    assert len(template_docs) == 1
    assert template_docs[0]["template_id"] == "order_status_reply"
    assert template_docs[0]["embedding"] == [
        float(len(config.templates[0].scenario)),
        1.0,
    ]
    assert template_docs[0]["embedding_model"] == "gemini-embedding-2"
    assert template_docs[0]["embedded_scenario"] == config.templates[0].scenario

    build_call = env.build_state["calls"][-1]
    assert [tool["name"] for tool in build_call["tools"]] == ["enabled_tool"]
    assert len(build_call["templates"]) == 1
    cached = env.registry.get("acme-ecom")
    assert cached is not None
    assert cached.version == 1


async def test_second_upsert_increments_version_and_replaces_templates(env):
    first = make_config()
    await env.registry.upsert_tenant(first)

    data = make_config().model_dump(mode="json")
    data["templates"].append(
        {
            **data["templates"][0],
            "id": "product_inquiry_reply",
            "scenario": "Customer asks about a product.",
        }
    )
    second = type(first).model_validate(data)

    result = await env.registry.upsert_tenant(second)

    assert result.config_version == 2
    assert result.status == "loaded"
    assert (await env.tenants.find_one({"namespace": "acme-ecom"}))[
        "config_version"
    ] == 2
    assert [doc["template_id"] for doc in env.templates.documents] == [
        "order_status_reply",
        "product_inquiry_reply",
    ]
    assert env.embedder.calls == [
        [first.templates[0].scenario],
        [second.templates[0].scenario, second.templates[1].scenario],
    ]
    assert env.registry.get("acme-ecom").version == 2


async def test_upsert_embedding_failure_saves_nothing(env):
    env.embedder.error = RuntimeError("embedding provider down")

    with pytest.raises(EmbeddingFailedError, match="embedding provider down"):
        await env.registry.upsert_tenant(make_config())

    assert env.tenants.documents == []
    assert env.templates.documents == []
    assert env.registry.get("acme-ecom") is None
    assert env.build_state["calls"] == []


async def test_upsert_embedding_failure_keeps_existing_tenant_unchanged(env):
    original = make_config()
    await env.registry.upsert_tenant(original)
    original_doc = deepcopy(env.tenants.documents[0])
    original_templates = deepcopy(env.templates.documents)
    original_cache = env.registry.get("acme-ecom")

    env.embedder.error = RuntimeError("embedding provider down")
    data = make_config().model_dump(mode="json")
    data["response"]["delivery"] = "send"
    changed = type(original).model_validate(data)

    with pytest.raises(EmbeddingFailedError):
        await env.registry.upsert_tenant(changed)

    assert env.tenants.documents == [original_doc]
    assert env.templates.documents == original_templates
    assert env.registry.get("acme-ecom") is original_cache


async def test_upsert_rejects_embedding_count_mismatch_without_saving(env):
    env.embedder.override = []

    with pytest.raises(EmbeddingFailedError, match="Embedding count"):
        await env.registry.upsert_tenant(make_config())

    assert env.tenants.documents == []
    assert env.templates.documents == []
    assert env.registry.get("acme-ecom") is None


async def test_failed_build_keeps_last_known_good_runtime(env):
    await env.registry.upsert_tenant(make_config())
    cached = env.registry.get("acme-ecom")
    runtime = cached.runtime

    env.build_state["fail"] = True
    data = make_config().model_dump(mode="json")
    data["response"]["delivery"] = "send"
    updated = type(make_config()).model_validate(data)

    result = await env.registry.upsert_tenant(updated)

    assert result == BuildResult(
        namespace="acme-ecom",
        config_version=2,
        status="error",
        error="RuntimeError: build exploded",
    )
    tenant_doc = await env.tenants.find_one({"namespace": "acme-ecom"})
    assert tenant_doc["config_version"] == 2
    assert tenant_doc["status"] == "error"
    assert tenant_doc["error"] == "RuntimeError: build exploded"
    assert tenant_doc["config"]["response"]["delivery"] == "send"

    still_cached = env.registry.get("acme-ecom")
    assert still_cached is cached
    assert still_cached.version == 1
    assert still_cached.runtime is runtime


async def test_reload_recovers_after_failed_build(env):
    await env.registry.upsert_tenant(make_config())
    env.build_state["fail"] = True
    data = make_config().model_dump(mode="json")
    data["response"]["delivery"] = "send"
    await env.registry.upsert_tenant(type(make_config()).model_validate(data))

    env.build_state["fail"] = False
    result = await env.registry.reload_tenant("acme-ecom")

    assert result.status == "loaded"
    assert result.config_version == 2
    assert env.registry.get("acme-ecom").version == 2
    tenant_doc = await env.tenants.find_one({"namespace": "acme-ecom"})
    assert tenant_doc["status"] == "loaded"
    assert tenant_doc["error"] is None
    assert (
        env.build_state["calls"][-1]["config"].response.delivery == "send"
    )


async def test_load_all_uses_stored_vectors_without_calling_embedder(env):
    config = make_config()
    await env.tenants.insert_one(
        {
            "namespace": "acme-ecom",
            "config_version": 3,
            "config": config.model_dump(mode="json"),
            "status": "loaded",
        }
    )
    await env.templates.insert_one(
        _stored_template_doc(
            "order_status_reply",
            config.templates[0].scenario,
            embedding=[1.0, 0.0],
        )
    )
    env.embedder.error = RuntimeError("startup must not embed")

    results = await env.registry.load_all()

    assert results == [
        BuildResult(
            namespace="acme-ecom",
            config_version=3,
            status="loaded",
            error=None,
        )
    ]
    assert env.embedder.calls == []
    assert env.registry.get("acme-ecom").version == 3
    assert (await env.tenants.find_one({"namespace": "acme-ecom"}))[
        "status"
    ] == "loaded"


async def test_load_all_marks_invalid_stored_config_as_error(env):
    await env.tenants.insert_one(
        {
            "namespace": "broken",
            "config_version": 4,
            "config": {"namespace": "broken"},
        }
    )

    results = await env.registry.load_all()

    assert len(results) == 1
    assert results[0].namespace == "broken"
    assert results[0].status == "error"
    assert results[0].error
    assert env.registry.get("broken") is None
    tenant_doc = await env.tenants.find_one({"namespace": "broken"})
    assert tenant_doc["status"] == "error"
    assert tenant_doc["error"] == results[0].error


async def test_load_all_marks_embedding_less_template_as_error(env):
    config = make_config()
    await env.tenants.insert_one(
        {
            "namespace": "acme-ecom",
            "config_version": 1,
            "config": config.model_dump(mode="json"),
        }
    )
    await env.templates.insert_one(
        _stored_template_doc("order_status_reply", "scenario", embedding=None)
    )

    results = await env.registry.load_all()

    assert results[0].status == "error"
    assert "Template load failed" in results[0].error
    assert env.registry.get("acme-ecom") is None


async def test_reload_reembeds_only_stale_templates(env):
    config = make_config()
    await env.tenants.insert_one(
        {
            "namespace": "acme-ecom",
            "config_version": 2,
            "config": config.model_dump(mode="json"),
        }
    )
    await env.templates.insert_many(
        [
            _stored_template_doc(
                "fresh",
                "Fresh scenario",
                embedded_scenario="Fresh scenario",
                embedding=[1.0, 0.0],
            ),
            _stored_template_doc(
                "missing_embedding",
                "Missing scenario",
                embedding=None,
            ),
            _stored_template_doc(
                "model_changed",
                "Model scenario",
                embedding=[0.5, 0.5],
                embedding_model="old-model",
            ),
            _stored_template_doc(
                "scenario_changed",
                "New scenario text",
                embedded_scenario="Old scenario text",
                embedding=[0.2, 0.8],
            ),
        ]
    )

    result = await env.registry.reload_tenant("acme-ecom")

    assert result.status == "loaded"
    assert env.embedder.calls == [
        ["Missing scenario", "Model scenario", "New scenario text"]
    ]
    docs = {
        doc["template_id"]: doc for doc in env.templates.documents
    }
    assert docs["fresh"]["embedding"] == [1.0, 0.0]
    assert docs["fresh"]["embedded_scenario"] == "Fresh scenario"
    for template_id, scenario in [
        ("missing_embedding", "Missing scenario"),
        ("model_changed", "Model scenario"),
        ("scenario_changed", "New scenario text"),
    ]:
        assert docs[template_id]["embedded_scenario"] == scenario
        assert docs[template_id]["embedding_model"] == "gemini-embedding-2"
        assert docs[template_id]["embedding"] is not None
        assert len(docs[template_id]["embedding"]) == 2


async def test_reload_refreshes_embeddings_when_model_changes(env):
    config = make_config()
    await env.tenants.insert_one(
        {
            "namespace": "acme-ecom",
            "config_version": 1,
            "config": config.model_dump(mode="json"),
        }
    )
    doc = _stored_template_doc(
        "order_status_reply",
        config.templates[0].scenario,
        embedding=[1.0, 0.0],
    )
    await env.templates.insert_one(doc)
    await env.registry.load_all()
    assert env.embedder.calls == []

    data = make_config().model_dump(mode="json")
    data["embedding"]["model"] = "gemini-embedding-new"
    new_config = type(config).model_validate(data)
    await env.tenants.update_one(
        {"namespace": "acme-ecom"},
        {"$set": {"config": new_config.model_dump(mode="json")}},
    )

    result = await env.registry.reload_tenant("acme-ecom")

    assert result.status == "loaded"
    assert env.embedder.calls == [[config.templates[0].scenario]]
    stored = await env.templates.find_one({"template_id": "order_status_reply"})
    assert stored["embedding_model"] == "gemini-embedding-new"


async def test_reload_missing_tenant_raises(env):
    with pytest.raises(TenantNotFoundError, match="missing"):
        await env.registry.reload_tenant("missing")


async def test_reload_failure_keeps_previous_runtime(env):
    await env.registry.upsert_tenant(make_config())
    cached = env.registry.get("acme-ecom")
    runtime = cached.runtime
    env.build_state["fail"] = True

    result = await env.registry.reload_tenant("acme-ecom")

    assert result.status == "error"
    assert "build exploded" in result.error
    assert env.registry.get("acme-ecom").runtime is runtime
    assert env.registry.get("acme-ecom").version == 1
    tenant_doc = await env.tenants.find_one({"namespace": "acme-ecom"})
    assert tenant_doc["status"] == "error"


async def test_reload_all_prunes_cache_for_removed_tenants(env):
    for namespace in ("acme-ecom", "other"):
        data = make_config().model_dump(mode="json")
        data["namespace"] = namespace
        await env.registry.upsert_tenant(type(make_config()).model_validate(data))
    assert env.registry.get("acme-ecom") is not None
    assert env.registry.get("other") is not None

    await env.tenants.delete_one({"namespace": "other"})
    results = await env.registry.reload_all()

    assert [result.namespace for result in results] == ["acme-ecom"]
    assert results[0].status == "loaded"
    assert env.registry.get("acme-ecom") is not None
    assert env.registry.get("other") is None


async def test_delete_tenant_removes_doc_and_cache_and_reports_existence(env):
    await env.registry.upsert_tenant(make_config())
    assert env.registry.get("acme-ecom") is not None

    assert await env.registry.delete_tenant("acme-ecom") is True
    assert env.registry.get("acme-ecom") is None
    assert await env.tenants.find_one({"namespace": "acme-ecom"}) is None
    assert len(env.templates.documents) == 1

    assert await env.registry.delete_tenant("acme-ecom") is False
    assert await env.registry.delete_tenant("unknown") is False


async def test_list_tenants_reports_active_version_and_strips_id(env):
    await env.registry.upsert_tenant(make_config())
    data = make_config().model_dump(mode="json")
    data["namespace"] = "unloaded"
    await env.tenants.insert_one(
        {
            "namespace": "unloaded",
            "config_version": 1,
            "config": data,
            "status": "error",
            "error": "stored failure",
        }
    )

    listings = await env.registry.list_tenants()

    assert [item["namespace"] for item in listings] == [
        "acme-ecom",
        "unloaded",
    ]
    assert all("_id" not in item for item in listings)
    assert listings[0]["active_config_version"] == 1
    assert listings[1]["active_config_version"] is None
    assert listings[1]["status"] == "error"
