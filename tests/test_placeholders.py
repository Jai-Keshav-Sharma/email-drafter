import pytest

from app.placeholders import extract_placeholders, validate_placeholders


def test_extract_placeholders_in_order_without_duplicates():
    body = "Hi {{customer_name}}, {{ order_status }} and {{customer_name}}"
    assert extract_placeholders(body) == ["customer_name", "order_status"]


def test_validate_placeholders_accepts_valid_names_and_spaces():
    validate_placeholders("Hi {{customer_name}}, order {{ order_id }} is ready.")


@pytest.mark.parametrize(
    "body",
    [
        "Hi {{first name}}",
        "Hi {{123name}}",
        "Hi {{customer-name}}",
        "Hi {{customer_name",
        "Hi customer_name}}",
        "Hi {{customer_name}} and {{",
    ],
)
def test_validate_placeholders_rejects_malformed(body):
    with pytest.raises(ValueError):
        validate_placeholders(body)
