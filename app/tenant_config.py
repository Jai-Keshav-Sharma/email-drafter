import json
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, Field, model_validator

from app.placeholders import extract_placeholders, validate_placeholders

DraftProvider = Literal["gemini", "openai", "anthropic"]
EmbeddingProvider = Literal["gemini", "openai"]
ResponseMode = Literal["template", "free_form"]
DeliveryMode = Literal["draft", "send"]
TemplateMatchingMethod = Literal["tags", "similarity"]
TemplateFormat = Literal["text", "html"]
TagMatchMode = Literal["all", "any"]

NonEmptyStr = Annotated[str, Field(min_length=1)]


class DraftingConfig(BaseModel):
    provider: DraftProvider
    model: NonEmptyStr


class EmbeddingConfig(BaseModel):
    provider: EmbeddingProvider
    model: NonEmptyStr


class TemplateMatchingConfig(BaseModel):
    method: TemplateMatchingMethod = "tags"
    similarity_threshold: float = Field(default=0.8, ge=0.0, le=1.0)


class FallbackConfig(BaseModel):
    """Fallback is enabled only when this block with a message is present."""

    message: NonEmptyStr
    on_no_match: bool = True
    on_unfilled_template: bool = True
    on_llm_error: bool = True


class ResponseConfig(BaseModel):
    mode: ResponseMode
    delivery: DeliveryMode
    template_matching: TemplateMatchingConfig = Field(
        default_factory=TemplateMatchingConfig
    )
    max_tool_rounds: int = Field(default=5, ge=1)
    fallback: FallbackConfig | None = None


class InstructionsConfig(BaseModel):
    system_prompt: NonEmptyStr
    examples: list[str] = []


class TemplateConfig(BaseModel):
    id: NonEmptyStr
    format: TemplateFormat = "text"
    match: TagMatchMode = "all"
    tags: list[NonEmptyStr] = Field(min_length=1)
    scenario: NonEmptyStr
    priority: int = 0
    body: NonEmptyStr

    @model_validator(mode="after")
    def template_valid(self):
        if len(self.tags) != len(set(self.tags)):
            raise ValueError(f"template {self.id!r} has duplicate tags")
        validate_placeholders(self.body)
        if not extract_placeholders(self.body):
            raise ValueError(
                f"template {self.id!r} must contain at least one {{{{placeholder}}}}"
            )
        return self


class TenantConfig(BaseModel):
    namespace: NonEmptyStr
    drafting: DraftingConfig
    embedding: EmbeddingConfig
    response: ResponseConfig
    instructions: InstructionsConfig
    templates: list[TemplateConfig] = []

    @model_validator(mode="after")
    def tenant_valid(self):
        ids = [template.id for template in self.templates]
        if len(ids) != len(set(ids)):
            raise ValueError("template ids must be unique within a namespace")
        if self.response.mode == "template" and not self.templates:
            raise ValueError("template mode requires at least one template")
        if self.response.fallback is not None and not self.response.fallback.message.strip():
            raise ValueError("fallback message must not be blank")
        return self


def parse_config(raw: str, content_type: str) -> TenantConfig:
    if "yaml" in content_type.lower():
        data = yaml.safe_load(raw)
    else:
        data = json.loads(raw)

    if data is None:
        raise ValueError("Config body is empty")

    return TenantConfig.model_validate(data)
