import asyncio

from langchain.embeddings import init_embeddings

from app.settings import settings
from app.tenant_config import EmbeddingConfig

EMBEDDING_PROVIDERS = {
    "gemini": "google_genai",
    "openai": "openai",
}
TIMEOUT_SECONDS = 30.0


def _api_key(provider: str) -> str:
    keys = {
        "openai": settings.openai_api_key,
        "gemini": settings.gemini_api_key,
    }
    key = keys[provider]
    if not key:
        raise ValueError(f"No API key configured for provider {provider!r}")
    return key


class Embedder:
    """API-backed text embeddings for template scenarios and incoming email."""

    def __init__(self, config: EmbeddingConfig) -> None:
        if config.provider not in EMBEDDING_PROVIDERS:
            raise ValueError(f"Unsupported embedding provider: {config.provider!r}")

        self._model = init_embeddings(
            model=config.model,
            provider=EMBEDDING_PROVIDERS[config.provider],
            api_key=_api_key(config.provider),
        )

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return await asyncio.wait_for(
            self._model.aembed_documents(texts), TIMEOUT_SECONDS
        )

    async def embed_query(self, text: str) -> list[float]:
        return await asyncio.wait_for(
            self._model.aembed_query(text), TIMEOUT_SECONDS
        )
