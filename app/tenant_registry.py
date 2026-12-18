import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timezone

from app.db import templates as templates_collection
from app.db import tenants as tenants_collection
from app.db import tools as tools_collection
from app.embeddings import Embedder
from app.graph import TenantRuntime, build_runtime
from app.templates import (
    Template,
    template_from_document,
    template_to_document,
)
from app.tenant_config import TenantConfig

logger = logging.getLogger(__name__)


class TenantNotFoundError(LookupError):
    pass


class EmbeddingFailedError(RuntimeError):
    """Scenario embeddings could not be computed; nothing was saved."""


@dataclass(frozen=True)
class CachedRuntime:
    namespace: str
    version: int
    runtime: TenantRuntime


@dataclass(frozen=True)
class BuildResult:
    namespace: str
    config_version: int
    status: str
    error: str | None


def _error_text(exc: Exception) -> str:
    return f"{type(exc).__name__}: {exc}"


class TenantRegistry:
    def __init__(self) -> None:
        self._cache: dict[str, CachedRuntime] = {}
        self._lock = asyncio.Lock()

    def get(self, namespace: str) -> CachedRuntime | None:
        return self._cache.get(namespace)

    async def load_all(self) -> list[BuildResult]:
        async with self._lock:
            self._cache.clear()
            documents = await self._tenant_documents()
            return [
                await self._rebuild_document_locked(document, refresh_templates=False)
                for document in documents
            ]

    async def reload_all(self) -> list[BuildResult]:
        async with self._lock:
            documents = await self._tenant_documents()
            namespaces = {document["namespace"] for document in documents}
            for stale in set(self._cache) - namespaces:
                self._cache.pop(stale, None)

            return [
                await self._rebuild_document_locked(document, refresh_templates=True)
                for document in documents
            ]

    async def upsert_tenant(self, config: TenantConfig) -> BuildResult:
        namespace = config.namespace

        # Embed before touching Mongo so an embedding failure changes nothing.
        vectors: list[list[float]] = []
        if config.templates:
            try:
                embedder = Embedder(config.embedding)
                vectors = await embedder.embed_documents(
                    [template.scenario for template in config.templates]
                )
                if len(vectors) != len(config.templates):
                    raise ValueError("Embedding count did not match template count")
            except Exception as exc:
                logger.error(
                    "Embedding failed namespace=%s error=%s",
                    namespace,
                    _error_text(exc),
                )
                raise EmbeddingFailedError(_error_text(exc)) from exc

        async with self._lock:
            now = datetime.now(timezone.utc)
            await tenants_collection.update_one(
                {"namespace": namespace},
                {
                    "$set": {
                        "config": config.model_dump(mode="json"),
                        "updated_at": now,
                    },
                    "$setOnInsert": {"created_at": now},
                    "$inc": {"config_version": 1},
                },
                upsert=True,
            )
            document = await tenants_collection.find_one({"namespace": namespace})
            assert document is not None
            version = int(document["config_version"])

            template_docs = [
                {
                    **template_to_document(
                        namespace,
                        template,
                        vector,
                        config.embedding.model,
                    ),
                    "updated_at": now,
                }
                for template, vector in zip(config.templates, vectors)
            ]
            await templates_collection.delete_many({"namespace": namespace})
            if template_docs:
                await templates_collection.insert_many(template_docs)

            templates = [template_from_document(doc) for doc in template_docs]
            return await self._rebuild_locked(namespace, version, config, templates)

    async def reload_tenant(self, namespace: str) -> BuildResult:
        async with self._lock:
            document = await tenants_collection.find_one({"namespace": namespace})
            if document is None:
                raise TenantNotFoundError(f"Tenant {namespace!r} not found")
            return await self._rebuild_document_locked(
                document, refresh_templates=True
            )

    async def delete_tenant(self, namespace: str) -> bool:
        async with self._lock:
            result = await tenants_collection.delete_one({"namespace": namespace})
            existed = result.deleted_count > 0
            cached = self._cache.pop(namespace, None)
            return existed or cached is not None

    async def list_tenants(self) -> list[dict]:
        documents = []
        async for document in tenants_collection.find({}).sort("namespace", 1):
            document.pop("_id", None)
            cached = self._cache.get(document["namespace"])
            document["active_config_version"] = cached.version if cached else None
            documents.append(document)
        return documents

    async def _tenant_documents(self) -> list[dict]:
        return [
            document
            async for document in tenants_collection.find({}).sort("namespace", 1)
        ]

    async def _rebuild_document_locked(
        self, document: dict, *, refresh_templates: bool
    ) -> BuildResult:
        namespace = document["namespace"]
        version = int(document.get("config_version", 1))
        try:
            config = TenantConfig.model_validate(document.get("config"))
        except Exception as exc:
            return await self._save_failure_locked(
                namespace, version, _error_text(exc)
            )

        try:
            templates = await self._load_templates_locked(
                namespace, config, refresh=refresh_templates
            )
        except Exception as exc:
            return await self._save_failure_locked(
                namespace,
                version,
                f"Template load failed: {_error_text(exc)}",
            )

        return await self._rebuild_locked(namespace, version, config, templates)

    async def _load_templates_locked(
        self, namespace: str, config: TenantConfig, *, refresh: bool
    ) -> list[Template]:
        documents = [
            document
            async for document in templates_collection.find(
                {"namespace": namespace}
            ).sort("template_id", 1)
        ]

        if refresh and documents:
            stale = [
                document
                for document in documents
                if document.get("scenario")
                and (
                    not document.get("embedding")
                    or document.get("embedding_model") != config.embedding.model
                    or document.get("embedded_scenario") != document.get("scenario")
                )
            ]
            if stale:
                embedder = Embedder(config.embedding)
                vectors = await embedder.embed_documents(
                    [document["scenario"] for document in stale]
                )
                now = datetime.now(timezone.utc)
                for document, vector in zip(stale, vectors):
                    await templates_collection.update_one(
                        {"_id": document["_id"]},
                        {
                            "$set": {
                                "embedding": vector,
                                "embedding_model": config.embedding.model,
                                "embedded_scenario": document["scenario"],
                                "updated_at": now,
                            }
                        },
                    )
                    document["embedding"] = vector
                    document["embedding_model"] = config.embedding.model
                    document["embedded_scenario"] = document["scenario"]

        return [template_from_document(document) for document in documents]

    async def _rebuild_locked(
        self,
        namespace: str,
        version: int,
        config: TenantConfig,
        templates: list[Template],
    ) -> BuildResult:
        tool_entries = [
            entry
            async for entry in tools_collection.find(
                {"namespace": namespace, "enabled": True}
            ).sort("name", 1)
        ]

        try:
            runtime = build_runtime(config, templates, tool_entries)
        except Exception as exc:
            return await self._save_failure_locked(
                namespace, version, _error_text(exc)
            )

        now = datetime.now(timezone.utc)
        await tenants_collection.update_one(
            {"namespace": namespace},
            {"$set": {"status": "loaded", "error": None, "updated_at": now}},
        )
        self._cache[namespace] = CachedRuntime(
            namespace=namespace, version=version, runtime=runtime
        )
        logger.info(
            "Loaded tenant namespace=%s config_version=%s templates=%s tools=%s",
            namespace,
            version,
            len(templates),
            len(tool_entries),
        )
        return BuildResult(
            namespace=namespace,
            config_version=version,
            status="loaded",
            error=None,
        )

    async def _save_failure_locked(
        self, namespace: str, version: int, error: str
    ) -> BuildResult:
        now = datetime.now(timezone.utc)
        await tenants_collection.update_one(
            {"namespace": namespace},
            {"$set": {"status": "error", "error": error, "updated_at": now}},
        )
        logger.error(
            "Tenant build failed namespace=%s config_version=%s error=%s",
            namespace,
            version,
            error,
        )
        return BuildResult(
            namespace=namespace,
            config_version=version,
            status="error",
            error=error,
        )
