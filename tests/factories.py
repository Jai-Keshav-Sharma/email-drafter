from copy import deepcopy

from app.tenant_config import TenantConfig


def config_dict(**response_overrides) -> dict:
    response = {
        "mode": "template",
        "delivery": "draft",
        "template_matching": {"method": "tags", "similarity_threshold": 0.8},
        "max_tool_rounds": 5,
    }
    response.update(response_overrides)
    return {
        "namespace": "acme-ecom",
        "drafting": {"provider": "gemini", "model": "gemini-3.5-flash-lite"},
        "embedding": {"provider": "gemini", "model": "gemini-embedding-2"},
        "response": response,
        "instructions": {
            "system_prompt": "You are the Acme support assistant.",
            "examples": ["Be warm and concise."],
        },
        "templates": [
            {
                "id": "order_status_reply",
                "format": "text",
                "match": "all",
                "tags": ["product_issue"],
                "scenario": "Customer asks about an existing order.",
                "priority": 0,
                "body": "Hi {{customer_name}}, {{order_status}}",
            }
        ],
    }


def make_config(**response_overrides) -> TenantConfig:
    return TenantConfig.model_validate(deepcopy(config_dict(**response_overrides)))


def make_template_doc(
    template_id: str = "order_status_reply",
    *,
    tags: list[str] | None = None,
    match: str = "all",
    priority: int = 0,
    body: str = "Hi {{customer_name}}, {{order_status}}",
    format: str = "text",
    scenario: str = "Customer asks about an existing order.",
    embedding: list[float] | None = None,
) -> dict:
    return {
        "namespace": "acme-ecom",
        "template_id": template_id,
        "format": format,
        "match": match,
        "tags": tags or ["product_issue"],
        "scenario": scenario,
        "priority": priority,
        "body": body,
        "embedding": embedding or [1.0, 0.0],
    }
