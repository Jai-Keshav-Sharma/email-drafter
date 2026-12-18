from app.agent import DraftResult
from app.outcomes import resolve_draft
from app.templates import template_from_document
from tests.factories import make_config, make_template_doc

TEMPLATE = template_from_document(make_template_doc())
MISSING_TEMPLATE = template_from_document(
    make_template_doc(format="html", body="<p>Hi {{customer_name}}</p>")
)


def _ready_state(template=None) -> dict:
    return {
        "outcome": "ready",
        "template": template,
        "result": DraftResult(body="Generated body"),
        "error": None,
        "missing_placeholders": [],
    }


def test_ready_template_returns_template_metadata_and_delivery():
    config = make_config(delivery="send")
    resolved = resolve_draft(config, "run1", _ready_state(TEMPLATE))
    assert resolved.failed is False
    assert resolved.response.action == "send"
    assert resolved.response.mode == "template"
    assert resolved.response.format == "text"
    assert resolved.response.template_id == "order_status_reply"
    assert resolved.response.body == "Generated body"
    assert resolved.response.fallback_reason is None


def test_ready_html_template_keeps_html_format():
    response = resolve_draft(
        make_config(), "run1", _ready_state(MISSING_TEMPLATE)
    ).response
    assert response.format == "html"
    assert response.mode == "template"


def test_ready_free_form_is_plain_text():
    resolved = resolve_draft(make_config(mode="free_form"), "run1", _ready_state())
    assert resolved.response.mode == "free_form"
    assert resolved.response.format == "text"
    assert resolved.response.template_id is None


def test_no_match_without_fallback_returns_none_action():
    state = {"outcome": "no_match", "template": None, "error": None}
    resolved = resolve_draft(make_config(), "run1", state)
    assert resolved.failed is False
    assert resolved.response.action == "none"
    assert resolved.response.mode == "none"
    assert resolved.response.body is None
    assert resolved.response.fallback_reason is None


def test_no_match_with_fallback_returns_configured_message():
    config = make_config(fallback={"message": "We will reply soon."})
    state = {"outcome": "no_match", "template": None, "error": None}
    resolved = resolve_draft(config, "run1", state)
    assert resolved.failed is False
    assert resolved.response.action == "draft"
    assert resolved.response.mode == "fallback"
    assert resolved.response.format == "text"
    assert resolved.response.body == "We will reply soon."
    assert resolved.response.template_id is None
    assert resolved.response.fallback_reason == "no_match"
    assert resolved.error is None


def test_no_match_fallback_flag_off_returns_none():
    config = make_config(
        fallback={"message": "We will reply soon.", "on_no_match": False}
    )
    state = {"outcome": "no_match", "template": None, "error": None}
    resolved = resolve_draft(config, "run1", state)
    assert resolved.failed is False
    assert resolved.response.action == "none"


def test_unfilled_placeholder_with_fallback_on():
    config = make_config(fallback={"message": "We will reply soon."})
    state = {
        "outcome": "unfilled_placeholders",
        "template": TEMPLATE,
        "error": "Unfilled placeholders: order_status",
        "missing_placeholders": ["order_status"],
    }
    resolved = resolve_draft(config, "run1", state)
    assert resolved.failed is False
    assert resolved.response.mode == "fallback"
    assert resolved.response.fallback_reason == "unfilled_placeholders"
    assert resolved.response.missing_placeholders == ["order_status"]
    assert resolved.error == "Unfilled placeholders: order_status"


def test_unfilled_placeholder_without_fallback_fails():
    state = {
        "outcome": "unfilled_placeholders",
        "template": TEMPLATE,
        "error": "Unfilled placeholders: order_status",
        "missing_placeholders": ["order_status"],
    }
    resolved = resolve_draft(make_config(), "run1", state)
    assert resolved.failed is True
    assert resolved.response is None
    assert resolved.error == "Unfilled placeholders: order_status"


def test_llm_error_fallback_flags_are_independent():
    state = {
        "outcome": "llm_error",
        "template": TEMPLATE,
        "error": "RuntimeError: provider down",
        "missing_placeholders": [],
    }

    on = resolve_draft(
        make_config(
            fallback={
                "message": "Fallback",
                "on_unfilled_template": False,
                "on_llm_error": True,
            }
        ),
        "run1",
        state,
    )
    assert on.failed is False
    assert on.response.fallback_reason == "llm_error"
    assert on.response.missing_placeholders == []

    off = resolve_draft(
        make_config(
            fallback={
                "message": "Fallback",
                "on_unfilled_template": True,
                "on_llm_error": False,
            }
        ),
        "run1",
        state,
    )
    assert off.failed is True
    assert off.error == "RuntimeError: provider down"


def test_fallback_uses_delivery_action():
    config = make_config(
        delivery="send", fallback={"message": "We will reply soon."}
    )
    state = {"outcome": "no_match", "template": None, "error": None}
    resolved = resolve_draft(config, "run1", state)
    assert resolved.response.action == "send"

def test_ready_state_without_result_is_a_failure():
    config = make_config()
    resolved = resolve_draft(
        config,
        "run-missing",
        {
            "outcome": "ready",
            "template": None,
            "result": None,
            "error": None,
            "missing_placeholders": [],
        },
    )
    assert resolved.failed is True
    assert resolved.response is None
    assert "without a draft" in resolved.error


def test_unknown_outcome_is_a_failure():
    resolved = resolve_draft(
        make_config(), "run-unknown", {"outcome": "something_else"}
    )
    assert resolved.failed is True
    assert resolved.response is None
    assert "Unexpected graph outcome" in resolved.error


def test_fallback_uses_send_action_and_plain_text_for_html_template():
    config = make_config(
        delivery="send",
        fallback={"message": "Fallback message"},
    )
    resolved = resolve_draft(
        config,
        "run-send",
        {
            "outcome": "unfilled_placeholders",
            "template": MISSING_TEMPLATE,
            "error": "Unfilled placeholders: customer_name",
            "missing_placeholders": ["customer_name"],
        },
    )
    assert resolved.failed is False
    assert resolved.response.action == "send"
    assert resolved.response.mode == "fallback"
    assert resolved.response.format == "text"
    assert resolved.response.body == "Fallback message"
    assert resolved.response.template_id is None
    assert resolved.response.missing_placeholders == ["customer_name"]

