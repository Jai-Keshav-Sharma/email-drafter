from app.placeholders import extract_placeholders
from app.schemas import Address, Email, Tag
from app.templates import Template
from app.tenant_config import InstructionsConfig


def format_address(address: Address) -> str:
    if address.name:
        return f"{address.name} <{address.email}>"
    return address.email


def format_addresses(addresses: list[Address]) -> str:
    return ", ".join(format_address(address) for address in addresses)


def format_email(email: Email) -> str:
    lines = [f"Mailbox: {email.mailbox}"]
    if email.subject:
        lines.append(f"Subject: {email.subject}")

    for message in email.messages:
        lines.append("")
        lines.append(f"From: {format_address(message.from_address)}")
        if message.sender:
            lines.append(f"Sender: {format_address(message.sender)}")
        if message.to:
            lines.append(f"To: {format_addresses(message.to)}")
        if message.cc:
            lines.append(f"Cc: {format_addresses(message.cc)}")
        if message.bcc:
            lines.append(f"Bcc: {format_addresses(message.bcc)}")
        if message.reply_to:
            lines.append(f"Reply-To: {format_addresses(message.reply_to)}")
        if message.sent_at:
            lines.append(f"Sent: {message.sent_at.isoformat()}")
        if message.received_at:
            lines.append(f"Received: {message.received_at.isoformat()}")
        lines.append("")
        lines.append(message.body_text)

    return "\n".join(lines).rstrip()


def format_tags(tags: list[Tag]) -> str:
    if not tags:
        return "(none)"
    return "\n".join(f"- {item.tag} (confidence {item.confidence:.2f})" for item in tags)


def build_system_prompt(instructions: InstructionsConfig) -> str:
    parts = [instructions.system_prompt.strip()]
    if instructions.examples:
        parts.append("")
        parts.append("Examples of tone and expected replies:")
        parts.extend(f"- {example}" for example in instructions.examples)
    parts.extend(
        [
            "",
            "Reply rules:",
            "- Return only the reply body, ready to send. Do not include a subject line or commentary about your process.",
            "- Never invent facts about orders, products, prices, availability, policies, or people. Call the available tools when you need facts that are not in the email thread.",
            "- When a template is provided, preserve its structure and format exactly, including HTML markup, and fill every placeholder.",
            "- If a template placeholder cannot be filled from the email thread or tool results, leave that placeholder unchanged and list its name in missing_placeholders. Never invent a value for a placeholder.",
            "- For free-form replies, return an empty missing_placeholders list.",
        ]
    )
    return "\n".join(parts)


def build_free_form_prompt(email: Email, tags: list[Tag]) -> str:
    return f"""Write a reply to the email thread below.

Email tags:
{format_tags(tags)}

Email thread:
{format_email(email)}

Instructions:
- Return the reply body in plain text.
- Call tools when you need facts to answer the customer.
- Return an empty missing_placeholders list.
"""


def build_template_prompt(email: Email, tags: list[Tag], template: Template) -> str:
    format_label = "HTML" if template.format == "html" else "plain text"
    if template.format == "html":
        structure_rule = (
            "Preserve every HTML tag, attribute, and layout detail from the template; "
            "the body must remain valid HTML."
        )
    else:
        structure_rule = (
            "Preserve the template's plain-text structure, line breaks, and wording "
            "outside the placeholders."
        )
    placeholders = ", ".join(
        "{{" + name + "}}" for name in extract_placeholders(template.body)
    )
    return f"""Fill in the reply template below to answer the email thread.

Email tags:
{format_tags(tags)}

Email thread:
{format_email(email)}

Template ID: {template.template_id}
Template format: {format_label}
Template body:
---
{template.body}
---

Placeholders: {placeholders}

Instructions:
- {structure_rule}
- Replace each placeholder with the right value from the email thread or tool results.
- If a placeholder cannot be filled, leave it unchanged and add its name (without braces) to missing_placeholders.
- Return the complete reply body in body and any unfilled placeholder names in missing_placeholders.
"""
