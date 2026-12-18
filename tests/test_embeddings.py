import asyncio

import pytest

from app import embeddings as embeddings_module
from app.embeddings import Embedder
from app.tenant_config import EmbeddingConfig


class FakeModel:
    def __init__(self):
        self.document_calls: list[list[str]] = []
        self.query_calls: list[str] = []
        self.error: Exception | None = None
        self.delay = 0.0

    async def aembed_documents(self, texts: list[str]) -> list[list[float]]:
        self.document_calls.append(list(texts))
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error is not None:
            raise self.error
        return [[float(len(text)), 1.0] for text in texts]

    async def aembed_query(self, text: str) -> list[float]:
        self.query_calls.append(text)
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error is not None:
            raise self.error
        return [1.0, 0.0]


@pytest.mark.parametrize(
    ("provider", "expected_provider"),
    [("gemini", "google_genai"), ("openai", "openai")],
)
async def test_embedder_initializes_provider_and_embeds_documents_and_query(
    monkeypatch, provider, expected_provider
):
    fake_model = FakeModel()
    init_calls: list[dict] = []

    def fake_init_embeddings(**kwargs):
        init_calls.append(kwargs)
        return fake_model

    monkeypatch.setattr(embeddings_module, "init_embeddings", fake_init_embeddings)
    monkeypatch.setattr(embeddings_module, "_api_key", lambda name: "test-key")
    config = EmbeddingConfig(provider=provider, model="example-embedding")

    embedder = Embedder(config)
    documents = await embedder.embed_documents(["one", "three"])
    query = await embedder.embed_query("question")

    assert init_calls == [
        {
            "model": "example-embedding",
            "provider": expected_provider,
            "api_key": "test-key",
        }
    ]
    assert documents == [[3.0, 1.0], [5.0, 1.0]]
    assert query == [1.0, 0.0]
    assert fake_model.document_calls == [["one", "three"]]
    assert fake_model.query_calls == ["question"]


def test_embedder_rejects_unsupported_provider(monkeypatch):
    config = EmbeddingConfig.model_construct(provider="anthropic", model="x")
    with pytest.raises(ValueError, match="Unsupported embedding provider"):
        Embedder(config)


def test_embedding_api_key_requires_configured_key(monkeypatch):
    monkeypatch.setattr(embeddings_module.settings, "openai_api_key", None)
    with pytest.raises(ValueError, match="No API key configured"):
        embeddings_module._api_key("openai")


async def test_embedder_propagates_provider_error(monkeypatch):
    fake_model = FakeModel()
    fake_model.error = RuntimeError("embedding provider down")
    monkeypatch.setattr(embeddings_module, "init_embeddings", lambda **kwargs: fake_model)
    monkeypatch.setattr(embeddings_module, "_api_key", lambda name: "test-key")
    embedder = Embedder(EmbeddingConfig(provider="gemini", model="example"))

    with pytest.raises(RuntimeError, match="embedding provider down"):
        await embedder.embed_query("question")
    with pytest.raises(RuntimeError, match="embedding provider down"):
        await embedder.embed_documents(["text"])


async def test_embedder_times_out_slow_provider_call(monkeypatch):
    fake_model = FakeModel()
    fake_model.delay = 1.0
    monkeypatch.setattr(embeddings_module, "init_embeddings", lambda **kwargs: fake_model)
    monkeypatch.setattr(embeddings_module, "_api_key", lambda name: "test-key")
    monkeypatch.setattr(embeddings_module, "TIMEOUT_SECONDS", 0.01)
    embedder = Embedder(EmbeddingConfig(provider="gemini", model="example"))

    with pytest.raises(TimeoutError):
        await embedder.embed_query("slow")
    with pytest.raises(TimeoutError):
        await embedder.embed_documents(["slow"])
