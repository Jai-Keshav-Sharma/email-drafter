from datetime import datetime, timezone

import pytest

from app.schemas import Address, Email, EmailMessage, Tag
from app.templates import (
    cosine_similarity,
    find_unfilled_placeholders,
    incoming_similarity_text,
    select_template_by_similarity,
    select_template_by_tags,
    template_from_document,
    template_to_document,
)
from tests.factories import make_template_doc


def _email(messages: list[tuple[str, str, str]], subject: str = "Re: order") -> Email:
    return Email(
        mailbox="support@acme.com",
        subject=subject,
        messages=[
            EmailMessage(
                **{
                    "from": Address(name=sender_name, email=sender_email),
                    "body_text": body,
                }
            )
            for sender_name, sender_email, body in messages
        ],
    )


def test_template_document_roundtrip():
    template = template_from_document(
        {
            **make_template_doc(),
            "embedding_model": "gemini-embedding-2",
            "embedded_scenario": "Customer asks about an existing order.",
        }
    )
    assert template.template_id == "order_status_reply"
    assert template.id == "order_status_reply"
    assert template.embedding == [1.0, 0.0]

    document = template_to_document(
        "acme-ecom", template, [0.5, 0.5], "gemini-embedding-2"
    )
    assert document["template_id"] == "order_status_reply"
    assert document["namespace"] == "acme-ecom"
    assert document["embedding"] == [0.5, 0.5]
    assert document["embedding_model"] == "gemini-embedding-2"
    assert document["embedded_scenario"] == "Customer asks about an existing order."


def test_tag_match_all_requires_every_tag():
    template = template_from_document(
        make_template_doc(tags=["product_issue", "payment_issue"], match="all")
    )
    assert select_template_by_tags([template], {"product_issue"}) is None
    assert (
        select_template_by_tags([template], {"product_issue", "payment_issue"})
        is template
    )


def test_tag_match_any_requires_one_tag():
    template = template_from_document(
        make_template_doc(tags=["product_issue", "payment_issue"], match="any")
    )
    assert select_template_by_tags([template], {"payment_issue"}) is template
    assert select_template_by_tags([template], {"other"}) is None


def test_tag_match_priority_then_template_id():
    low = template_from_document(make_template_doc("a_low", priority=0))
    high = template_from_document(make_template_doc("b_high", priority=2))
    tie = template_from_document(make_template_doc("c_tie", priority=2))
    assert select_template_by_tags([low, high, tie], {"product_issue"}) is high
    assert select_template_by_tags([tie, high], {"product_issue"}) is high


def test_cosine_similarity_basic_and_dimension_mismatch():
    assert cosine_similarity([1.0, 0.0], [1.0, 0.0]) == pytest.approx(1.0)
    assert cosine_similarity([1.0, 0.0], [0.0, 1.0]) == pytest.approx(0.0)
    assert cosine_similarity([0.0, 0.0], [1.0, 0.0]) == 0.0
    with pytest.raises(ValueError):
        cosine_similarity([1.0], [1.0, 2.0])


def test_similarity_threshold_and_ranking():
    close = template_from_document(
        make_template_doc("a_close", embedding=[1.0, 0.0])
    )
    far = template_from_document(
        make_template_doc("b_far", embedding=[0.0, 1.0])
    )
    assert (
        select_template_by_similarity([far, close], [1.0, 0.0], 0.8) is close
    )
    assert select_template_by_similarity([far, close], [1.0, 0.0], 1.01) is None


def test_similarity_ties_break_by_priority_then_id():
    first = template_from_document(
        make_template_doc("a_first", priority=0, embedding=[1.0, 0.0])
    )
    higher = template_from_document(
        make_template_doc("b_higher", priority=1, embedding=[1.0, 0.0])
    )
    assert (
        select_template_by_similarity([first, higher], [1.0, 0.0], 0.8) is higher
    )


def test_incoming_text_uses_latest_inbound_and_subject():
    email = _email(
        [
            ("Customer", "customer@example.com", "First message"),
            ("Support", "support@acme.com", "Our reply"),
            ("Customer", "CUSTOMER@example.com", "Latest question"),
        ]
    )
    assert (
        incoming_similarity_text(email)
        == "Subject: Re: order\n\nLatest question"
    )


def test_incoming_text_falls_back_to_last_message_when_all_outbound():
    email = _email([("Support", "support@acme.com", "Only message")], subject="")
    assert incoming_similarity_text(email) == "Only message"


def test_find_unfilled_placeholders_uses_reported_and_leftover():
    template = "Hi {{customer_name}}, order {{order_id}} is {{order_status}}."
    assert find_unfilled_placeholders(template, [], "Hi Daniel, order 1234 is shipped.") == []
    assert find_unfilled_placeholders(
        template, ["order_status"], "Hi Daniel, order 1234 is shipped."
    ) == ["order_status"]
    assert find_unfilled_placeholders(
        template, [], "Hi {{customer_name}}, order 1234 is shipped."
    ) == ["customer_name"]
    assert find_unfilled_placeholders(
        template, ["other_name"], "Hi {{customer_name}}, order 1234 is shipped."
    ) == ["customer_name"]

def test_similarity_prefers_highest_score_before_priority():
    lower_score_high_priority = template_from_document(
        make_template_doc(
            "a_high_priority", priority=10, embedding=[0.8, 0.6]
        )
    )
    higher_score_low_priority = template_from_document(
        make_template_doc(
            "b_best_score", priority=0, embedding=[1.0, 0.0]
        )
    )

    selected = select_template_by_similarity(
        [lower_score_high_priority, higher_score_low_priority],
        [1.0, 0.0],
        0.7,
    )

    assert selected is higher_score_low_priority


def test_similarity_same_score_and_priority_breaks_by_template_id():
    first = template_from_document(
        make_template_doc("b_second", priority=1, embedding=[1.0, 0.0])
    )
    second = template_from_document(
        make_template_doc("a_first", priority=1, embedding=[1.0, 0.0])
    )

    assert select_template_by_similarity([first, second], [1.0, 0.0], 0.8) is second


def test_similarity_returns_none_when_no_template_meets_threshold():
    template = template_from_document(
        make_template_doc(embedding=[0.0, 1.0])
    )
    assert select_template_by_similarity([template], [1.0, 0.0], 0.2) is None
    assert select_template_by_similarity([], [1.0, 0.0], 0.2) is None


def test_tag_matching_returns_none_for_empty_templates_or_no_matches():
    assert select_template_by_tags([], {"product_issue"}) is None
    template = template_from_document(
        make_template_doc(tags=["product_issue", "billing"], match="any")
    )
    assert select_template_by_tags([template], set()) is None
    assert select_template_by_tags([template], {"unrelated"}) is None


def test_cosine_similarity_handles_opposite_and_zero_vectors():
    assert cosine_similarity([1.0, 0.0], [-1.0, 0.0]) == pytest.approx(-1.0)
    assert cosine_similarity([0.0, 0.0], [0.0, 0.0]) == 0.0


def test_find_unfilled_placeholders_ignores_unrelated_and_duplicate_reports():
    template = "Hi {{customer_name}}, your order is ready."
    assert (
        find_unfilled_placeholders(
            template,
            ["not_in_template", "not_in_template"],
            "Hi Daniel, your order is ready.",
        )
        == []
    )


def test_find_unfilled_placeholders_reports_duplicate_leftover_token():
    template = "Hi {{customer_name}}, {{customer_name}}."
    assert find_unfilled_placeholders(template, [], "Hi Daniel, {{customer_name}}.") == [
        "customer_name"
    ]

