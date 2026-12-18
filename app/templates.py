import math
from typing import Any

from pydantic import Field

from app.placeholders import extract_placeholders
from app.schemas import Email
from app.tenant_config import TemplateConfig


class Template(TemplateConfig):
    """Runtime template: config fields plus tenant namespace and scenario vector."""

    namespace: str = Field(min_length=1)
    embedding: list[float]

    @property
    def template_id(self) -> str:
        return self.id


def template_to_document(
    namespace: str,
    template: TemplateConfig,
    embedding: list[float],
    embedding_model: str,
) -> dict[str, Any]:
    """Build the MongoDB document for one seeded template."""
    return {
        "namespace": namespace,
        "template_id": template.id,
        "format": template.format,
        "match": template.match,
        "tags": list(template.tags),
        "scenario": template.scenario,
        "priority": template.priority,
        "body": template.body,
        "embedding": embedding,
        "embedding_model": embedding_model,
        "embedded_scenario": template.scenario,
    }


def template_from_document(document: dict[str, Any]) -> Template:
    """Validate a template document loaded from MongoDB."""
    data = dict(document)
    data["id"] = data.pop("template_id")
    data.pop("_id", None)
    return Template.model_validate(data)


def cosine_similarity(left: list[float], right: list[float]) -> float:
    if len(left) != len(right):
        raise ValueError(
            f"Embedding dimensions differ: {len(left)} and {len(right)}"
        )
    dot = math.fsum(a * b for a, b in zip(left, right))
    left_norm = math.sqrt(math.fsum(a * a for a in left))
    right_norm = math.sqrt(math.fsum(b * b for b in right))
    if left_norm == 0.0 or right_norm == 0.0:
        return 0.0
    return dot / (left_norm * right_norm)


def select_template_by_tags(
    templates: list[Template], tag_names: set[str]
) -> Template | None:
    """Deterministic tag match: highest priority, then template_id."""
    matched = []
    for template in templates:
        if template.match == "all":
            applies = all(tag in tag_names for tag in template.tags)
        else:
            applies = any(tag in tag_names for tag in template.tags)
        if applies:
            matched.append(template)

    if not matched:
        return None
    return min(matched, key=lambda item: (-item.priority, item.template_id))


def select_template_by_similarity(
    templates: list[Template], query_embedding: list[float], threshold: float
) -> Template | None:
    """Confident cosine match: highest similarity, then priority, then template_id."""
    scored: list[tuple[float, Template]] = []
    for template in templates:
        score = cosine_similarity(template.embedding, query_embedding)
        if score >= threshold:
            scored.append((score, template))

    if not scored:
        return None
    return min(
        scored,
        key=lambda item: (-item[0], -item[1].priority, item[1].template_id),
    )[1]


def incoming_similarity_text(email: Email) -> str:
    """Subject plus the latest inbound message's plain text."""
    inbound = email.messages[-1]
    for message in reversed(email.messages):
        if message.from_address.email.lower() != email.mailbox.lower():
            inbound = message
            break

    body = inbound.body_text.strip()
    subject = email.subject.strip()
    if subject:
        return f"Subject: {subject}\n\n{body}"
    return body


def find_unfilled_placeholders(
    template_body: str,
    reported_missing: list[str],
    result_body: str,
) -> list[str]:
    """Placeholders reported missing or still present in the generated body."""
    expected = set(extract_placeholders(template_body))
    leftover = set(extract_placeholders(result_body))
    return sorted(expected & (set(reported_missing) | leftover))
