import re

TOKEN_RE = re.compile(r"\{\{(.*?)\}\}", re.DOTALL)
IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def extract_placeholders(body: str) -> list[str]:
    """Return placeholder names in first-seen order."""
    names = [token.strip() for token in TOKEN_RE.findall(body)]
    return list(dict.fromkeys(names))


def validate_placeholders(body: str) -> None:
    """Reject malformed placeholder braces and invalid placeholder names."""
    tokens = TOKEN_RE.findall(body)
    if body.count("{{") != len(tokens) or body.count("}}") != len(tokens):
        raise ValueError("Unbalanced or malformed placeholder braces")

    for token in tokens:
        name = token.strip()
        if not IDENTIFIER_RE.match(name):
            raise ValueError(
                "Invalid placeholder '{{" + token + "}}': "
                "names must match [A-Za-z_][A-Za-z0-9_]*"
            )
