import json
from types import SimpleNamespace

import pytest
import yaml
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app import routes as routes_module
from app.agent import DraftResult
from app.errors import register_error_handlers
from app.routes import admin_router, v1_router
from app.settings import settings
from app.templates import template_from_document
from app.tenant_config import TenantConfig
from app.tenant_registry import BuildResult, EmbeddingFailedError, TenantNotFoundError
from app.tools import TOOL_CATALOG
from app.tools.runtime import build_tools
from tests.factories import config_dict, make_config, make_template_doc

API_HEADERS = {"X-API-Key": settings.api_key}
ADMIN_HEADERS = {"X-API-Key": settings.admin_api_key}


def _payload(**overrides) -> dict:
    payload = {
        "namespace": "acme-ecom",
        "source": "gmail",
        "mailbox": "support@acme.com",
        "message_id": "msg-1",
        "thread_id": "thread-1",
        "subject": "Where is my order 1234?",
        "messages": [
            {
                "message_id": "msg-1",
                "internet_message_id": "<msg-1@example.com>",
                "from": {"name": "Daniel", "email": "daniel@example.com"},
                "to": [{"name": "Acme Support", "email": "support@acme.com"}],
                "sent_at": "2026-12-18T10:00:00Z",
                "body_text": "Hi, can you tell me where my order 1234 is?",
            }
        ],
        "tags": [{"tag": "product_issue", "confidence": 0.96}],
    }
    payload.update(overrides)
    return payload


class FakeGraph:
    def __init__(self, state: dict | None = None, error: Exception | None = None):
        self.state = state or {}
        self.error = error
        self.inputs: list[dict] = []

    async def ainvoke(self, inputs: dict) -> dict:
        self.inputs.append(inputs)
        if self.error is not None:
            raise self.error
        return self.state


class FakeRegistry:
    def __init__(self, cached=None):
        self.cached = cached
        self.upsert_result = BuildResult("acme-ecom", 1, "loaded", None)
        self.upsert_error: Exception | None = None
        self.reload_result = BuildResult("acme-ecom", 1, "loaded", None)
        self.reload_error: Exception | None = None
        self.delete_result = True
        self.reload_all_results: list[BuildResult] = []
        self.tenants: list[dict] = []
        self.upserted_configs: list[TenantConfig] = []
        self.deleted: list[str] = []

    def get(self, namespace: str):
        if self.cached is not None and self.cached.namespace == namespace:
            return self.cached
        return None

    async def upsert_tenant(self, config: TenantConfig):
        if self.upsert_error is not None:
            raise self.upsert_error
        self.upserted_configs.append(config)
        return self.upsert_result

    async def delete_tenant(self, namespace: str) -> bool:
        self.deleted.append(namespace)
        return self.delete_result

    async def reload_tenant(self, namespace: str):
        if self.reload_error is not None:
            raise self.reload_error
        return self.reload_result

    async def reload_all(self):
        return self.reload_all_results

    async def list_tenants(self):
        return self.tenants


def _cached(graph, config: TenantConfig | None = None):
    config = config or make_config()
    runtime = SimpleNamespace(config=config, graph=graph)
    return SimpleNamespace(
        namespace=config.namespace, version=4, runtime=runtime
    )


def _app(registry: FakeRegistry) -> FastAPI:
    app = FastAPI()
    app.state.registry = registry
    register_error_handlers(app)
    app.include_router(v1_router)
    app.include_router(admin_router)
    return app


def _client(registry: FakeRegistry) -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=_app(registry)),
        base_url="http://test",
    )


def _template():
    return template_from_document(make_template_doc())


@pytest.fixture
def saved_runs(monkeypatch):
    runs: list[dict] = []

    async def fake_save_run(run: dict) -> None:
        runs.append(run)

    monkeypatch.setattr(routes_module, "save_run", fake_save_run)
    return runs


async def test_draft_success_returns_template_and_stores_run(saved_runs):
    template = _template()
    graph = FakeGraph(
        state={
            "outcome": "ready",
            "template": template,
            "result": DraftResult(
                body="Hi Daniel, order 1234 has shipped.",
                missing_placeholders=[],
            ),
            "error": None,
            "missing_placeholders": [],
        }
    )
    registry = FakeRegistry(cached=_cached(graph))

    async with _client(registry) as client:
        response = await client.post(
            "/v1/draft", headers=API_HEADERS, json=_payload()
        )

    assert response.status_code == 200
    data = response.json()
    assert data["action"] == "draft"
    assert data["mode"] == "template"
    assert data["format"] == "text"
    assert data["template_id"] == "order_status_reply"
    assert data["body"] == "Hi Daniel, order 1234 has shipped."
    assert data["fallback_reason"] is None
    assert data["missing_placeholders"] == []

    assert len(saved_runs) == 1
    run = saved_runs[0]
    assert run["run_id"] == data["run_id"]
    assert run["namespace"] == "acme-ecom"
    assert run["source"] == "gmail"
    assert run["config_version"] == 4
    assert run["template_id"] == "order_status_reply"
    assert run["outcome"] == "ready"
    assert run["output"] == data
    assert run["error"] is None
    assert run["tool_calls"] == []
    assert run["timings_ms"]["total"] >= 0
    assert run["messages"][0]["from"] == {
        "name": "Daniel",
        "email": "daniel@example.com",
    }
    assert run["tags"] == [{"tag": "product_issue", "confidence": 0.96}]
    assert run["response"]["mode"] == "template"
    assert graph.inputs[0]["email"].subject == "Where is my order 1234?"


async def test_draft_free_form_success_returns_plain_text(saved_runs):
    config = make_config(mode="free_form")
    graph = FakeGraph(
        state={
            "outcome": "ready",
            "template": None,
            "result": DraftResult(body="Hi Daniel, we can help."),
            "error": None,
            "missing_placeholders": [],
        }
    )
    registry = FakeRegistry(cached=_cached(graph, config))

    async with _client(registry) as client:
        response = await client.post(
            "/v1/draft", headers=API_HEADERS, json=_payload()
        )

    assert response.status_code == 200
    data = response.json()
    assert data["action"] == "draft"
    assert data["mode"] == "free_form"
    assert data["format"] == "text"
    assert data["template_id"] is None
    assert data["body"] == "Hi Daniel, we can help."
    assert saved_runs[0]["template_id"] is None


async def test_draft_no_match_returns_fallback_message(saved_runs):
    config = make_config(fallback={"message": "We will get back to you soon."})
    graph = FakeGraph(
        state={"outcome": "no_match", "template": None, "error": None}
    )
    registry = FakeRegistry(cached=_cached(graph, config))

    async with _client(registry) as client:
        response = await client.post(
            "/v1/draft", headers=API_HEADERS, json=_payload()
        )

    assert response.status_code == 200
    data = response.json()
    assert data["action"] == "draft"
    assert data["mode"] == "fallback"
    assert data["format"] == "text"
    assert data["template_id"] is None
    assert data["body"] == "We will get back to you soon."
    assert data["fallback_reason"] == "no_match"
    assert saved_runs[0]["outcome"] == "no_match"
    assert saved_runs[0]["output"] == data


async def test_draft_graph_exception_returns_502_and_stores_failed_run(saved_runs):
    graph = FakeGraph(error=RuntimeError("graph exploded"))
    registry = FakeRegistry(cached=_cached(graph))

    async with _client(registry) as client:
        response = await client.post(
            "/v1/draft", headers=API_HEADERS, json=_payload()
        )

    assert response.status_code == 502
    error = response.json()["error"]
    assert error["code"] == "drafting_failed"
    assert error["message"] == "Drafting failed"
    assert error["run_id"]
    assert saved_runs[0]["run_id"] == error["run_id"]
    assert saved_runs[0]["outcome"] == "graph_error"
    assert saved_runs[0]["output"] is None
    assert saved_runs[0]["template_id"] is None
    assert "RuntimeError: graph exploded" in saved_runs[0]["error"]


async def test_draft_resolution_failure_returns_502_and_stores_error(saved_runs):
    template = _template()
    graph = FakeGraph(
        state={
            "outcome": "llm_error",
            "template": template,
            "error": "RuntimeError: provider down",
            "missing_placeholders": [],
        }
    )
    registry = FakeRegistry(cached=_cached(graph))

    async with _client(registry) as client:
        response = await client.post(
            "/v1/draft", headers=API_HEADERS, json=_payload()
        )

    assert response.status_code == 502
    error = response.json()["error"]
    assert error["code"] == "drafting_failed"
    assert error["run_id"] == saved_runs[0]["run_id"]
    assert saved_runs[0]["outcome"] == "llm_error"
    assert saved_runs[0]["template_id"] == "order_status_reply"
    assert saved_runs[0]["output"] is None
    assert saved_runs[0]["error"] == "RuntimeError: provider down"


async def test_draft_records_tool_calls_during_graph_invocation(saved_runs):
    spec = TOOL_CATALOG["lookup_order_status"]
    entry = {
        "namespace": "acme-ecom",
        "name": spec.name,
        "description": spec.description,
        "parameters": spec.parameters,
        "handler": spec.handler_name,
        "enabled": True,
    }
    template = _template()

    class ToolCallingGraph:
        async def ainvoke(self, inputs: dict) -> dict:
            tools = build_tools([entry])
            result = await tools[0].ainvoke({"order_id": "1234"})
            assert result["found"] is True
            return {
                "outcome": "ready",
                "template": template,
                "result": DraftResult(body="Hi Daniel, order 1234 shipped."),
                "error": None,
                "missing_placeholders": [],
            }

    registry = FakeRegistry(cached=_cached(ToolCallingGraph()))

    async with _client(registry) as client:
        response = await client.post(
            "/v1/draft", headers=API_HEADERS, json=_payload()
        )

    assert response.status_code == 200
    tool_calls = saved_runs[0]["tool_calls"]
    assert len(tool_calls) == 1
    assert tool_calls[0]["tool"] == "lookup_order_status"
    assert tool_calls[0]["arguments"] == {"order_id": "1234"}
    assert tool_calls[0]["error"] is None
    assert tool_calls[0]["result"]["status"] == "shipped"


@pytest.mark.parametrize(
    "headers",
    [{}, {"X-API-Key": "wrong-key"}],
)
async def test_draft_rejects_missing_or_wrong_api_key(headers):
    registry = FakeRegistry()
    async with _client(registry) as client:
        response = await client.post(
            "/v1/draft", headers=headers, json=_payload()
        )

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "APIKey"
    assert response.json()["error"]["code"] == "unauthorized"


async def test_admin_rejects_the_v1_api_key():
    registry = FakeRegistry()
    async with _client(registry) as client:
        response = await client.get("/admin/tenants", headers=API_HEADERS)

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"


async def test_draft_unknown_tenant_returns_404_envelope():
    registry = FakeRegistry()
    async with _client(registry) as client:
        response = await client.post(
            "/v1/draft", headers=API_HEADERS, json=_payload()
        )

    assert response.status_code == 404
    error = response.json()["error"]
    assert error["code"] == "tenant_not_found"
    assert "acme-ecom" in error["message"]
    assert error["run_id"] is None


async def test_draft_validation_error_uses_envelope():
    registry = FakeRegistry()
    async with _client(registry) as client:
        response = await client.post(
            "/v1/draft",
            headers=API_HEADERS,
            json={"namespace": "acme-ecom", "source": "invalid"},
        )

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "validation_error"
    assert "body." in error["message"]
    assert error["run_id"] is None


async def test_unknown_route_and_wrong_method_use_error_envelope():
    registry = FakeRegistry()
    async with _client(registry) as client:
        missing = await client.get("/does-not-exist", headers=API_HEADERS)
        wrong_method = await client.get("/v1/draft", headers=API_HEADERS)

    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "not_found"
    assert wrong_method.status_code == 405
    assert wrong_method.json()["error"]["code"] == "method_not_allowed"


async def test_admin_upsert_accepts_json_config():
    registry = FakeRegistry()
    registry.upsert_result = BuildResult("acme-ecom", 2, "loaded", None)

    async with _client(registry) as client:
        response = await client.post(
            "/admin/tenants",
            headers={**ADMIN_HEADERS, "Content-Type": "application/json"},
            content=json.dumps(config_dict()),
        )

    assert response.status_code == 200
    assert response.json() == {
        "namespace": "acme-ecom",
        "config_version": 2,
        "status": "loaded",
        "error": None,
    }
    assert registry.upserted_configs[0].namespace == "acme-ecom"


async def test_admin_upsert_accepts_yaml_config():
    registry = FakeRegistry()
    async with _client(registry) as client:
        response = await client.post(
            "/admin/tenants",
            headers={**ADMIN_HEADERS, "Content-Type": "application/yaml"},
            content=yaml.safe_dump(config_dict()).encode("utf-8"),
        )

    assert response.status_code == 200
    assert len(registry.upserted_configs) == 1


@pytest.mark.parametrize(
    ("content_type", "content"),
    [
        ("application/json", "{bad json"),
        ("application/json", json.dumps({"namespace": "acme-ecom"})),
        ("application/yaml", "namespace: [unclosed"),
    ],
)
async def test_admin_upsert_rejects_invalid_config(content_type, content):
    registry = FakeRegistry()
    async with _client(registry) as client:
        response = await client.post(
            "/admin/tenants",
            headers={**ADMIN_HEADERS, "Content-Type": content_type},
            content=content.encode("utf-8"),
        )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_tenant_config"
    assert registry.upserted_configs == []


async def test_admin_upsert_returns_502_on_embedding_failure():
    registry = FakeRegistry()
    registry.upsert_error = EmbeddingFailedError("embedding provider down")

    async with _client(registry) as client:
        response = await client.post(
            "/admin/tenants",
            headers={**ADMIN_HEADERS, "Content-Type": "application/json"},
            content=json.dumps(config_dict()),
        )

    assert response.status_code == 502
    assert response.json()["error"]["code"] == "embedding_failed"
    assert "embedding provider down" in response.json()["error"]["message"]


async def test_admin_delete_reports_missing_and_existing_tenants():
    registry = FakeRegistry()
    registry.delete_result = False
    async with _client(registry) as client:
        missing = await client.post(
            "/admin/tenant/delete",
            headers=ADMIN_HEADERS,
            json={"namespace": "missing"},
        )

    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "tenant_not_found"

    registry.delete_result = True
    async with _client(registry) as client:
        deleted = await client.post(
            "/admin/tenant/delete",
            headers=ADMIN_HEADERS,
            json={"namespace": "acme-ecom"},
        )

    assert deleted.status_code == 200
    assert deleted.json() == {"namespace": "acme-ecom", "deleted": True}
    assert registry.deleted == ["missing", "acme-ecom"]


async def test_admin_reload_routes_return_build_results():
    registry = FakeRegistry()
    registry.reload_result = BuildResult("acme-ecom", 3, "loaded", None)
    registry.reload_all_results = [
        BuildResult("acme-ecom", 3, "loaded", None),
        BuildResult("other", 1, "error", "boom"),
    ]
    registry.tenants = [{"namespace": "acme-ecom", "active_config_version": 3}]

    async with _client(registry) as client:
        one = await client.post(
            "/admin/tenant/reload",
            headers=ADMIN_HEADERS,
            json={"namespace": "acme-ecom"},
        )
        listing = await client.get("/admin/tenants", headers=ADMIN_HEADERS)
        all_result = await client.post("/admin/reload", headers=ADMIN_HEADERS)

    assert one.status_code == 200
    assert one.json() == {
        "namespace": "acme-ecom",
        "config_version": 3,
        "status": "loaded",
        "error": None,
    }
    assert listing.status_code == 200
    assert listing.json() == [
        {"namespace": "acme-ecom", "active_config_version": 3}
    ]
    assert all_result.status_code == 200
    assert all_result.json() == [
        {
            "namespace": "acme-ecom",
            "config_version": 3,
            "status": "loaded",
            "error": None,
        },
        {
            "namespace": "other",
            "config_version": 1,
            "status": "error",
            "error": "boom",
        },
    ]


async def test_admin_reload_missing_tenant_returns_404():
    registry = FakeRegistry()
    registry.reload_error = TenantNotFoundError("Tenant 'missing' not found")

    async with _client(registry) as client:
        response = await client.post(
            "/admin/tenant/reload",
            headers=ADMIN_HEADERS,
            json={"namespace": "missing"},
        )

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "tenant_not_found"


async def test_admin_validation_error_on_namespace_body():
    registry = FakeRegistry()
    async with _client(registry) as client:
        response = await client.post(
            "/admin/tenant/delete", headers=ADMIN_HEADERS, json={"namespace": ""}
        )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"
