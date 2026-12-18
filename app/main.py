import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app import db
from app.errors import register_error_handlers
from app.routes import admin_router, v1_router
from app.tenant_registry import TenantRegistry

logging.basicConfig(level=logging.WARNING)
logging.getLogger("app").setLevel(logging.INFO)


@asynccontextmanager
async def lifespan(app: FastAPI):
    registry = TenantRegistry()
    app.state.registry = registry
    try:
        await db.ensure_indexes()
        await registry.load_all()
        yield
    finally:
        await db.close()


app = FastAPI(
    title="Email Drafter Service",
    version="0.1.0",
    lifespan=lifespan,
)
register_error_handlers(app)
app.include_router(v1_router)
app.include_router(admin_router)


@app.get("/health", tags=["ops"])
async def health() -> dict[str, str]:
    """Liveness probe: the process is up and serving requests."""
    return {"status": "ok"}
