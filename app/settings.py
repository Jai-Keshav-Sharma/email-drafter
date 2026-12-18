from pathlib import Path

from dotenv import load_dotenv
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=BASE_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    mongodb_uri: str
    mongodb_db: str = "email_drafter"
    mongodb_tenants_collection: str = "tenants"
    mongodb_templates_collection: str = "templates"
    mongodb_tools_collection: str = "tool_registry"
    mongodb_runs_collection: str = "runs"

    api_key: str = Field(min_length=1)
    admin_api_key: str = Field(min_length=1)

    openai_api_key: str | None = None
    anthropic_api_key: str | None = None
    gemini_api_key: str | None = None


settings = Settings()
