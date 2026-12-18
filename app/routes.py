import logging
import time
import uuid
from datetime import datetime, timezone
from typing import Annotated

import yaml
from fastapi import APIRouter, Depends, Request, Security
from pydantic import BaseModel, Field

from app.auth import require_admin_key, require_api_key
from app.db import save_run
from app.errors import api_error
from app.outcomes import resolve_draft
from app.schemas import DraftRequest, DraftResponse, Email
from app.tenant_config import TenantConfig, parse_config
from app.tenant_registry import (
    BuildResult,
    EmbeddingFailedError,
    TenantNotFoundError,
    TenantRegistry,
)
from app.tools.runtime import start_recording, stop_recording

logger = logging.getLogger(__name__)

TENANT_CONFIG_SCHEMA = TenantConfig.model_json_schema()
TENANT_CONFIG_OPENAPI = {
    "requestBody": {
        "required": True,
        "content": {
            "application/json": {"schema": TENANT_CONFIG_SCHEMA},
            "application/yaml": {"schema": TENANT_CONFIG_SCHEMA},
        },
    }
}


class NamespaceRequest(BaseModel):
    namespace: str = Field(min_length=1)


def get_registry(request: Request) -> TenantRegistry:
    return request.app.state.registry


RegistryDep = Annotated[TenantRegistry, Depends(get_registry)]

v1_router = APIRouter(
    prefix="/v1",
    tags=["v1"],
    dependencies=[Security(require_api_key)],
)
admin_router = APIRouter(
    prefix="/admin",
    tags=["admin"],
    dependencies=[Security(require_admin_key)],
)


def _build_result_dict(result: BuildResult) -> dict:
    return {
        "namespace": result.namespace,
        "config_version": result.config_version,
        "status": result.status,
        "error": result.error,
    }


@v1_router.post("/draft", response_model=DraftResponse)
async def draft_email(
    payload: DraftRequest, registry: RegistryDep
) -> DraftResponse:
    """Draft a reply for one tagged email thread."""
    cached = registry.get(payload.namespace)
    if cached is None:
        raise api_error(
            404,
            "tenant_not_found",
            f"Tenant {payload.namespace!r} is not loaded",
        )

    runtime = cached.runtime
    email = Email(
        mailbox=payload.mailbox,
        subject=payload.subject,
        messages=payload.messages,
    )
    run_id = uuid.uuid4().hex
    created_at = datetime.now(timezone.utc)
    base_run = {
        "run_id": run_id,
        "namespace": payload.namespace,
        "config_version": cached.version,
        "source": payload.source,
        "mailbox": payload.mailbox,
        "message_id": payload.message_id,
        "thread_id": payload.thread_id,
        "subject": payload.subject,
        "messages": [
            message.model_dump(by_alias=True, mode="json")
            for message in payload.messages
        ],
        "tags": [tag.model_dump(mode="json") for tag in payload.tags],
        "drafting": runtime.config.drafting.model_dump(mode="json"),
        "response": runtime.config.response.model_dump(mode="json"),
        "created_at": created_at,
    }

    tool_calls: list[dict] = []
    token = start_recording(tool_calls)
    started = time.perf_counter()
    state: dict = {}
    failure: Exception | None = None
    try:
        state = await runtime.graph.ainvoke(
            {"email": email, "tags": payload.tags}
        )
    except Exception as exc:
        failure = exc
    finally:
        stop_recording(token)

    total_ms = round((time.perf_counter() - started) * 1000, 1)
    if failure is not None:
        error = f"{type(failure).__name__}: {failure}"
        await save_run(
            {
                **base_run,
                "template_id": None,
                "outcome": "graph_error",
                "tool_calls": tool_calls,
                "missing_placeholders": [],
                "output": None,
                "timings_ms": {"total": total_ms},
                "error": error,
            }
        )
        logger.error(
            "Graph invocation failed namespace=%s run_id=%s error=%s",
            payload.namespace,
            run_id,
            error,
        )
        raise api_error(
            502, "drafting_failed", "Drafting failed", run_id=run_id
        ) from failure

    resolved = resolve_draft(runtime.config, run_id, state)
    template = state.get("template")
    await save_run(
        {
            **base_run,
            "template_id": template.template_id if template is not None else None,
            "outcome": resolved.outcome,
            "tool_calls": tool_calls,
            "missing_placeholders": resolved.missing_placeholders,
            "output": (
                resolved.response.model_dump(mode="json")
                if resolved.response is not None
                else None
            ),
            "timings_ms": {"total": total_ms},
            "error": resolved.error,
        }
    )
    if resolved.failed:
        logger.error(
            "Drafting failed namespace=%s run_id=%s outcome=%s error=%s",
            payload.namespace,
            run_id,
            resolved.outcome,
            resolved.error,
        )
        raise api_error(
            502, "drafting_failed", "Drafting failed", run_id=run_id
        )

    assert resolved.response is not None
    return resolved.response


@admin_router.post("/tenants", openapi_extra=TENANT_CONFIG_OPENAPI)
async def upsert_tenant(request: Request, registry: RegistryDep) -> dict:
    """Create or update a tenant from a JSON or YAML config body."""
    try:
        raw = (await request.body()).decode("utf-8")
        config = parse_config(raw, request.headers.get("content-type", ""))
    except (ValueError, yaml.YAMLError) as exc:
        raise api_error(400, "invalid_tenant_config", str(exc)) from exc

    try:
        result = await registry.upsert_tenant(config)
    except EmbeddingFailedError as exc:
        raise api_error(502, "embedding_failed", str(exc)) from exc
    return _build_result_dict(result)


@admin_router.post("/tenant/delete")
async def delete_tenant(payload: NamespaceRequest, registry: RegistryDep) -> dict:
    """Delete a tenant and unload its cached runtime."""
    if not await registry.delete_tenant(payload.namespace):
        raise api_error(
            404,
            "tenant_not_found",
            f"Tenant {payload.namespace!r} not found",
        )
    return {"namespace": payload.namespace, "deleted": True}


@admin_router.post("/tenant/reload")
async def reload_tenant(payload: NamespaceRequest, registry: RegistryDep) -> dict:
    """Rebuild one tenant from its stored config, templates, and tools."""
    try:
        result = await registry.reload_tenant(payload.namespace)
    except TenantNotFoundError as exc:
        raise api_error(404, "tenant_not_found", str(exc)) from exc
    return _build_result_dict(result)


@admin_router.post("/reload")
async def reload_all(registry: RegistryDep) -> list[dict]:
    """Rebuild all tenants."""
    results = await registry.reload_all()
    return [_build_result_dict(result) for result in results]


@admin_router.get("/tenants")
async def list_tenants(registry: RegistryDep) -> list[dict]:
    """List tenants with status and active cached config version."""
    return await registry.list_tenants()
