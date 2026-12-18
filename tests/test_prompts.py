from datetime import datetime, timezone

from app.placeholders import extract_placeholders
from app.prompts import (
    build_free_form_prompt,
    build_system_prompt,
    build_template_prompt,
    format_address,
    format_addresses,
    format_email,
    format_tags,
)
from app.schemas import Address, Email, EmailMessage, Tag
from app.templates import template_from_document
from app.tenant_config import InstructionsConfig
from tests.factories import make_template_doc


def _address(name: str, email_value: str) -> Address:
    return Address(name=name, email=email_value)


def _email() -> Email:
    return Email(
        mailbox="support@acme.com",
        subject="Order 1234",
        messages=[
            EmailMessage(
                **{
                    "from": _address("Daniel", "daniel@example.com"),
                    "sender": _address("Mailer", "mailer@example.com"),
                    "to": [_address("Acme Support", "support@acme.com")],
                    "cc": [_address("Manager", "manager@example.com")],
                    "bcc": [_address("Archive", "archive@example.com")],
                    "reply_to": [_address("Replies", "replies@example.com")],
                    "sent_at": datetime(2026, 12, 18, 10, 0, tzinfo=timezone.utc),
                    "received_at": datetime(
                        2026, 12, 18, 10, 1, tzinfo=timezone.utc
                    ),
                    "body_text": "Where is my order?",
                }
            )
        ],
    )


def test_format_address_and_addresses_include_optional_names():
    assert format_address(Address(email="plain@example.com")) == "plain@example.com"
    assert (
        format_address(Address(name="Daniel", email="daniel@example.com"))
        == "Daniel <daniel@example.com>"
    )
    assert (
        format_addresses(
            [
                Address(name="Daniel", email="daniel@example.com"),
                Address(email="plain@example.com"),
            ]
        )
        == "Daniel <daniel@example.com>, plain@example.com"
    )


def test_format_email_includes_all_optional_headers_and_body():
    text = format_email(_email())

    assert text.startswith("Mailbox: support@acme.com\nSubject: Order 1234")
    assert "From: Daniel <daniel@example.com>" in text
    assert "Sender: Mailer <mailer@example.com>" in text
    assert "To: Acme Support <support@acme.com>" in text
    assert "Cc: Manager <manager@example.com>" in text
    assert "Bcc: Archive <archive@example.com>" in text
    assert "Reply-To: Replies <replies@example.com>" in text
    assert "Sent: 2026-12-18T10:00:00+00:00" in text
    assert "Received: 2026-12-18T10:01:00+00:00" in text
    assert "Where is my order?" in text
    assert not text.endswith("\n")


def test_format_email_omits_missing_subject_and_optional_fields():
    email = Email(
        mailbox="support@acme.com",
        messages=[
            EmailMessage(
                **{
                    "from": Address(email="customer@example.com"),
                    "body_text": "Hello",
                }
            )
        ],
    )
    text = format_email(email)
    assert "Subject:" not in text
    assert "From: customer@example.com" in text
    assert "Sender:" not in text
    assert "To:" not in text
    assert text.endswith("Hello")


def test_format_tags_none_and_present():
    assert format_tags([]) == "(none)"
    assert format_tags(
        [Tag(tag="product_issue", confidence=0.96)]
    ) == "- product_issue (confidence 0.96)"


def test_build_system_prompt_includes_examples_and_rules():
    prompt = build_system_prompt(
        InstructionsConfig(
            system_prompt="  Be concise.  ",
            examples=["Example one", "Example two"],
        )
    )
    assert prompt.startswith("Be concise.\n")
    assert "Examples of tone and expected replies:" in prompt
    assert "- Example one" in prompt
    assert "- Example two" in prompt
    assert "Never invent facts" in prompt
    assert "missing_placeholders" in prompt


def test_build_system_prompt_without_examples_skips_examples_section():
    prompt = build_system_prompt(
        InstructionsConfig(system_prompt="Be concise.", examples=[])
    )
    assert "Examples of tone and expected replies:" not in prompt
    assert "Reply rules:" in prompt


def test_build_free_form_prompt_includes_tags_email_and_plain_text_rule():
    prompt = build_free_form_prompt(
        _email(), [Tag(tag="product_issue", confidence=0.9)]
    )
    assert "Email tags:\n- product_issue (confidence 0.90)" in prompt
    assert "Where is my order?" in prompt
    assert "Return the reply body in plain text." in prompt
    assert "Return an empty missing_placeholders list." in prompt


def test_build_template_prompt_for_text_template():
    template = template_from_document(
        make_template_doc(body="Hi {{customer_name}}, {{order_status}}")
    )
    prompt = build_template_prompt(_email(), [], template)

    assert "Template ID: order_status_reply" in prompt
    assert "Template format: plain text" in prompt
    assert "Preserve the template's plain-text structure" in prompt
    assert "Placeholders: {{customer_name}}, {{order_status}}" in prompt
    assert "{{order_status}}" in prompt


def test_build_template_prompt_for_html_template_enforces_html_structure():
    template = template_from_document(
        make_template_doc(
            template_id="html_reply",
            format="html",
            body="<p>Hi {{customer_name}}</p>",
        )
    )
    prompt = build_template_prompt(_email(), [], template)

    assert "Template format: HTML" in prompt
    assert "Preserve every HTML tag, attribute, and layout detail" in prompt
    assert "Placeholders: {{customer_name}}" in prompt
    assert extract_placeholders(template.body) == ["customer_name"]
