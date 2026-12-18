from pathlib import Path

import pytest
from pydantic import ValidationError

from app.tenant_config import TenantConfig, parse_config
from tests.factories import config_dict


def test_example_yaml_parses():
    raw = Path("examples/acme-ecom.yaml").read_text(encoding="utf-8")
    config = parse_config(raw, "application/yaml")
    assert config.namespace == "acme-ecom"
    assert config.response.mode == "template"
    assert config.response.template_matching.method == "tags"
    assert [template.id for template in config.templates] == [
        "order_status_reply",
        "product_inquiry_reply",
    ]
    assert config.templates[1].format == "html"


def test_fallback_is_off_when_block_is_absent():
    config = TenantConfig.model_validate(config_dict())
    assert config.response.fallback is None


def test_fallback_flags_default_to_enabled_when_message_present():
    data = config_dict(fallback={"message": "We will reply soon."})
    config = TenantConfig.model_validate(data)
    assert config.response.fallback is not None
    assert config.response.fallback.on_no_match is True
    assert config.response.fallback.on_unfilled_template is True
    assert config.response.fallback.on_llm_error is True


def test_fallback_flags_can_be_disabled_independently():
    data = config_dict(
        fallback={
            "message": "We will reply soon.",
            "on_no_match": False,
            "on_unfilled_template": True,
            "on_llm_error": False,
        }
    )
    fallback = TenantConfig.model_validate(data).response.fallback
    assert fallback is not None
    assert fallback.on_no_match is False
    assert fallback.on_unfilled_template is True
    assert fallback.on_llm_error is False


def test_fallback_requires_message():
    data = config_dict(fallback={"on_no_match": True})
    with pytest.raises(ValidationError):
        TenantConfig.model_validate(data)


def test_template_mode_requires_templates():
    data = config_dict()
    data["templates"] = []
    with pytest.raises(ValidationError, match="template mode requires"):
        TenantConfig.model_validate(data)


def test_free_form_mode_allows_no_templates():
    data = config_dict(mode="free_form")
    data["templates"] = []
    config = TenantConfig.model_validate(data)
    assert config.templates == []


def test_duplicate_template_ids_rejected():
    data = config_dict()
    data["templates"].append(dict(data["templates"][0]))
    with pytest.raises(ValidationError, match="template ids must be unique"):
        TenantConfig.model_validate(data)


def test_template_requires_placeholder():
    data = config_dict()
    data["templates"][0]["body"] = "Hi customer, your order is ready."
    with pytest.raises(ValidationError, match="must contain at least one"):
        TenantConfig.model_validate(data)


def test_template_rejects_bad_placeholder_name():
    data = config_dict()
    data["templates"][0]["body"] = "Hi {{first name}}"
    with pytest.raises(ValidationError, match="Invalid placeholder"):
        TenantConfig.model_validate(data)


def test_template_rejects_duplicate_tags():
    data = config_dict()
    data["templates"][0]["tags"] = ["product_issue", "product_issue"]
    with pytest.raises(ValidationError, match="duplicate tags"):
        TenantConfig.model_validate(data)


def test_parse_invalid_json_raises_value_error():
    with pytest.raises(ValueError):
        parse_config("{bad", "application/json")

def test_parse_config_accepts_json_and_yaml_content_types():
    from app.tenant_config import parse_config

    raw_json = '{"namespace": "acme-ecom", "drafting": {"provider": "gemini", "model": "gemini-3.5-flash-lite"}, "embedding": {"provider": "gemini", "model": "gemini-embedding-2"}, "response": {"mode": "free_form", "delivery": "draft"}, "instructions": {"system_prompt": "Help."}}'
    raw_yaml = """
namespace: acme-ecom
drafting:
  provider: gemini
  model: gemini-3.5-flash-lite
embedding:
  provider: gemini
  model: gemini-embedding-2
response:
  mode: free_form
  delivery: draft
instructions:
  system_prompt: Help.
"""
    assert parse_config(raw_json, "application/json").namespace == "acme-ecom"
    assert parse_config(raw_yaml, "application/yaml").namespace == "acme-ecom"


def test_parse_empty_config_rejected():
    from app.tenant_config import parse_config

    with pytest.raises(ValueError, match="empty"):
        parse_config("", "application/yaml")
    with pytest.raises(ValueError, match="empty"):
        parse_config("null", "application/json")


def test_config_rejects_unsupported_provider_and_invalid_limits():
    data = config_dict()
    data["embedding"]["provider"] = "anthropic"
    with pytest.raises(ValidationError):
        TenantConfig.model_validate(data)

    data = config_dict(max_tool_rounds=0)
    with pytest.raises(ValidationError):
        TenantConfig.model_validate(data)

    data = config_dict(template_matching={"method": "similarity", "similarity_threshold": 1.5})
    with pytest.raises(ValidationError):
        TenantConfig.model_validate(data)


def test_config_rejects_empty_template_tags_and_blank_fallback_message():
    data = config_dict()
    data["templates"][0]["tags"] = []
    with pytest.raises(ValidationError):
        TenantConfig.model_validate(data)

    data = config_dict(fallback={"message": "   "})
    with pytest.raises(ValidationError, match="fallback message must not be blank"):
        TenantConfig.model_validate(data)

