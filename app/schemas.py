from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

EmailSource = Literal["gmail", "outlook", "other"]
DraftAction = Literal["draft", "send", "none"]
DraftMode = Literal["template", "free_form", "fallback", "none"]
DraftFormat = Literal["text", "html"]
FallbackReason = Literal["no_match", "unfilled_placeholders", "llm_error"]


class Address(BaseModel):
    """A mailbox with an optional display name."""

    name: str = ""
    email: str = Field(min_length=1)


class EmailMessage(BaseModel):
    """One message inside the email thread."""

    model_config = ConfigDict(populate_by_name=True)

    message_id: str | None = None
    internet_message_id: str | None = None
    from_address: Address = Field(alias="from")
    sender: Address | None = None
    to: list[Address] = []
    cc: list[Address] = []
    bcc: list[Address] = []
    reply_to: list[Address] = []
    sent_at: datetime | None = None
    received_at: datetime | None = None
    body_text: str = Field(min_length=1)
    body_html: str | None = None


class Email(BaseModel):
    """Internal: the email passed into the graph and providers."""

    mailbox: str = Field(min_length=1)
    subject: str = ""
    messages: list[EmailMessage] = Field(min_length=1)


class Tag(BaseModel):
    """A tag assigned to the email by the tagging service."""

    tag: str = Field(min_length=1)
    confidence: float = Field(ge=0.0, le=1.0)


class DraftRequest(BaseModel):
    """Body of POST /v1/draft."""

    namespace: str = Field(min_length=1)
    source: EmailSource
    mailbox: str = Field(min_length=1)
    message_id: str = Field(min_length=1)
    thread_id: str | None = None
    subject: str = ""
    messages: list[EmailMessage] = Field(min_length=1)
    tags: list[Tag] = []


class DraftResponse(BaseModel):
    run_id: str
    action: DraftAction
    mode: DraftMode
    format: DraftFormat
    template_id: str | None = None
    body: str | None = None
    missing_placeholders: list[str] = []
    fallback_reason: FallbackReason | None = None
