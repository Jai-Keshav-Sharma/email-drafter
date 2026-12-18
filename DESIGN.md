# Email Drafter — Design Notes

Status: **design decisions captured; ready for implementation.**
Last updated: 2026-12-18
Purpose: capture every agreed decision so nothing is lost between sessions.

---

## 1. Goal

Self-hosted, open-source email drafting / reply service. The connector sends a
canonical email thread plus its tags, and this service returns a reply (or a
fallback message) that the connector either saves as a provider draft or sends.

- Framework: **FastAPI**, **LangGraph** (with LangChain agents/tools), **Python**
  (async everywhere).
- Store: **MongoDB** only. No Redis, no vector database, no message broker.
- Separate repository and separate deployable, shaped like the tagging service.
- Called synchronously over HTTP by the email connector. No credentials for
  Gmail or Microsoft Graph live here.
- Examples use `gemini-3.5-flash-lite` for the drafting LLM and
  `gemini-embedding-2` for embeddings.

---

## 2. System boundary

```text
inbound mail
   │
   ▼
email-connector ──▶ email-tagging ──▶ tags
   │
   ├──▶ email-drafter (this service) ──▶ { action, mode, format, body }
   │
   ▼
Gmail / Outlook:
   action=draft  → create draft in the thread
   action=send   → send reply in the thread
   action=none   → do nothing
```

The connector owns provider OAuth credentials, fetching, normalization,
creating drafts, sending, loop prevention (skip automated/bulk/self mail, one
auto-reply per inbound message), and idempotency. This service decides what to
write and whether the result is a draft, a send, or nothing.

---

## 3. Graph

```text
POST /v1/draft  (namespace, email context, tags)
        │
        ▼
 tenant graph (compiled per namespace, cached in process)
        │
        ├── response.mode = free_form ───────────────────────────────┐
        │                                                             │
        └── response.mode = template                                  │
                │                                                     │
                ├── template_matching.method = tags                   │
                │      deterministic match on template tags           │
                │                                                     │
                └── template_matching.method = similarity             │
                       cosine similarity in process                   │
                              │                                       │
                              ├── confident match → load template ────┤
                              │                                       │
                              └── no match → fallback / no output     │
                                                                      ▼
                                            drafting agent (LLM + tools loop)
                                              • free-form or fills template
                                                placeholders
                                              • calls tools from the tenant's
                                                tool registry as needed
                                              • returns structured result:
                                                body + missing placeholders
                                                                      │
                                  missing placeholders ─▶ fallback / error
                                                                      │
                                                                      ▼
                                                              final output
```

There is **no validator node**. The only checks are deterministic and local:
the similarity threshold, tag rules, and whether all template placeholders were
filled.

---

## 4. Tenant configuration

Tenant configuration is a YAML/JSON file in the repository (example lives in
`examples/`), seeded into MongoDB under the tenant's `namespace`. It contains
the response decisions, instructions, prompts, and templates. Mongo is the
source of truth after seeding, like the tagging service. Tools are the
exception: tools are code (see §6) and are seeded separately into Mongo.

Draft schema:

```yaml
namespace: acme-ecom

drafting:
  provider: gemini            # gemini | openai | anthropic
  model: gemini-3.5-flash-lite

embedding:
  provider: gemini            # gemini | openai (API embeddings)
  model: gemini-embedding-2

response:
  mode: template              # template | free_form
  delivery: draft             # draft | send
  template_matching:
    method: tags              # tags | similarity
    similarity_threshold: 0.8
  max_tool_rounds: 5
  fallback:
    message: "Thanks for reaching out. Our team will get back to you shortly."
    on_no_match: true
    on_unfilled_template: true
    on_llm_error: true

instructions:
  system_prompt: |
    You are the support assistant for Acme Ecom. Match the brand voice:
    warm, concise, never invent prices, availability, or order facts.
  examples:
    - "Customer: Do you have the X200 in stock? / Reply: ..."

templates:
  - id: product_inquiry_reply
    format: text              # text | html
    match: all                # all | any: how template tags must match
    tags: [product_inquiry]
    scenario: "Customer asks about product features, price, or availability."
    priority: 0
    body: |
      Hi {{customer_name}},

      Thanks for asking about {{product_name}}. {{answer}}

      Best,
      Acme Support
```

- `response.mode` selects template-based or free-form generation.
- `response.delivery` selects whether the result is a draft or a send. It is
  returned as `action`, and the connector executes it. This keeps one config
  per tenant and lets the connector stay generic while keeping its send gates.
- `response.template_matching.method` selects tag-based or similarity-based
  template fetching.
- `embedding.provider/model` is used both when seeding template scenarios and
  when embedding incoming email at request time. API-based embeddings only; no
  local embedding model in v1. The same model must be used on both sides; if
  the embedding model changes, template scenarios must be re-embedded.
- `response.max_tool_rounds` bounds the agent tool loop.
- `response.fallback` is optional:
  - If `message` is absent, fallback is off for all cases.
  - If `message` is present, each case is controlled by its own flag:
    `on_no_match`, `on_unfilled_template`, `on_llm_error`. Flags default to
    `true` when the message is present.
  - `on_llm_error` covers provider errors, tool errors, loop exhaustion, and
    invalid structured output.
- `instructions.system_prompt` is the detailed system prompt with brand voice;
  `instructions.examples` are few-shot examples.
- YAML and JSON are both accepted. Invalid config is rejected with `400`.

---

## 5. Templates

Templates live in MongoDB per tenant in a `templates` collection (name
configurable) and are reloaded on restart/admin reload. Each template has:

- `namespace`, `template_id`, `format` (`text` | `html`), `body` with
  `{{placeholder}}` placeholders
- `tags` used for tag-based matching, plus `match: all | any`
- `scenario` text for similarity matching, plus its stored embedding vector
- `priority` for ordering when more than one template matches

Matching:

- **Tags method:** deterministic match on the email's tags. `match: all`
  requires all of the template's tags to be present; `match: any` requires at
  least one. The highest `priority` wins; ties break by `template_id`.
- **Similarity method:** compare the incoming scenario against stored template
  scenario embeddings with cosine similarity, computed in process (no vector
  database); only a match at or above `similarity_threshold` is confident. The
  highest similarity wins; ties break by `priority`, then `template_id`.
- Incoming email text embedded for similarity: subject + latest inbound
  message body (plain text).

Behavior:

- If there is no confident template match: use the fallback message when
  `fallback.on_no_match` is enabled; otherwise return no output (`action=none`).
- On the template path, the LLM is instructed to fill the template's
  placeholders from the email context and tool results while preserving the
  template structure (including HTML markup for `format: html`).
- If any placeholder cannot be filled: use the fallback message when
  `fallback.on_unfilled_template` is enabled; otherwise fail with `502`.
- Fallback output is plain text with `mode: fallback` and `format: text`.

---

## 6. Agent loop and tools

- The drafting LLM runs an **agent loop** and calls tools itself based on tool
  names, descriptions, and parameter schemas. No pre-fetching step.
- Built with LangChain/LangGraph's prebuilt agent (`create_agent`), which is a
  compiled LangGraph graph. Tools are bound to the model; the loop continues
  until the model stops calling tools or returns structured output.
- Loop bound: `max_tool_rounds` (mapped to the graph's recursion limit). If
  exceeded, handle as an LLM failure.
- Structured output: a Pydantic `DraftResult { body: str, missing_placeholders:
  list[str] }` passed as `response_format`. LangChain picks the provider's
  native structured output or tool-calling strategy automatically. No separate
  validator node.
- Tools are user-authored Python in this repository, then seeded into the
  per-tenant `tool_registry` collection in MongoDB. Each entry stores the tool
  name, description, parameter schema, handler name, and enabled flag. The
  handler must exist in the code registry; seeding rejects handlers that do not
  exist. Config files cannot define tools.
- At runtime, enabled registry entries for the tenant are resolved to their
  code handlers and passed to the agent. Code is the execution source; Mongo is
  the per-tenant availability and description source.
- Seed script: `scripts/seed_tools.py --namespace <namespace>`.

---

## 7. Delivery: draft vs send

Both modes use the same flow:

- `delivery: draft` — the connector creates a draft in the thread. A human
  reviews and sends it.
- `delivery: send` — the connector sends the reply in the thread through its
  send gate (loop prevention, idempotency, one auto-reply per inbound message,
  `Auto-Submitted: auto-replied`).

The drafter returns `action` (`draft` | `send` | `none`) and `format` (`text` |
`html`) with the body. The connector performs the provider operation:

- **Gmail:** send/draft uses a raw RFC 2822 MIME message (base64url) with
  matching `Subject`, `In-Reply-To`, `References`, and `threadId`. HTML bodies
  are written as a `text/html; charset=UTF-8` MIME part so Gmail renders the
  markup, not literal tags.
- **Outlook:** `createReply` creates the draft in the thread, then the draft
  body is set with `body: { contentType: "Html", content: ... }` for HTML
  templates, or `contentType: "Text"` for plain text.

---

## 8. API and output contract

Request (same canonical email shape as the tagging service, plus tags):

```json
{
  "namespace": "acme-ecom",
  "source": "gmail",
  "mailbox": "support@acme.com",
  "message_id": "18f2c9b7d1a2",
  "thread_id": "18f2c9a1e4b0",
  "subject": "Re: order 1234",
  "messages": [ ... ],
  "tags": [ { "tag": "product_inquiry", "confidence": 0.95 } ]
}
```

Response:

```json
{
  "run_id": "...",
  "action": "draft",
  "mode": "template",
  "format": "text",
  "template_id": "product_inquiry_reply",
  "body": "Hi Daniel, ...",
  "missing_placeholders": [],
  "fallback_reason": null
}
```

- `action` is `draft`, `send`, or `none`.
- `mode` is `template`, `free_form`, `fallback`, or `none`.
- `format` is `text` or `html`; fallback and none output are `text`.
- `template_id` is null for free-form, fallback, and none.
- `fallback_reason` is `no_match`, `unfilled_placeholders`, or `llm_error` when
  `mode` is `fallback`, otherwise null.
- When fallback is disabled for an error case (LLM/provider/tool/loop error,
  unfilled placeholders), the request fails with `502 drafting_failed`,
  consistent with the tagging service; the failed run is stored with the error.
- Runs store the email context, tags, mode, template used, tool calls, final
  output, and error for audit and debugging.

---

## 9. Decisions

| # | Decision | Rationale / notes |
|---|---|---|
| D1 | Templates live in Mongo with scenario text and an embedding vector. Per-tenant config chooses tag-based or cosine-similarity template fetching. | Enables deterministic tag routing and scenario-level matching without re-seeding. |
| D2 | Tenant config chooses `template` or `free_form` generation. Template mode with no confident match returns no output or the configured fallback message. | User controls behavior per tenant; no silent guessing. |
| D3 | Templates require placeholders. The LLM fills them from email context or tool results. If a placeholder cannot be filled, use fallback or fail. | Prevents missing or invented facts from being emitted. |
| D4 | The LLM runs an agent loop and calls tools itself. No pre-fetching step. | Tools are chosen from their descriptions at generation time. |
| D5 | No validator node. | Not needed; deterministic checks cover template match threshold and placeholder completeness. |
| D6 | Both draft creation and send are supported and configurable per tenant. | Connector executes the chosen action. |
| D7 | A repo config file holds response decisions, instructions, prompts, and templates. Tools are code in the repo, seeded into the per-tenant `tool_registry` collection. | Tools cannot be defined by config alone. |
| D8 | Connector owns provider credentials, sending, loop prevention, and idempotency; this service is a synchronous HTTP dependency with Mongo as its only store. | Matches the tagging and connector architecture. |
| D9 | `delivery: draft | send` lives in this service's tenant config and is returned as `action`; the connector executes it and keeps its send gates. | One config per tenant; connector stays generic. |
| D10 | Embeddings use provider APIs (config `embedding.provider/model`, API keys from env). Same model for template seeding and requests; re-embed templates on model change. Incoming text for similarity is subject + latest inbound message. | Simple and reliable; no local embedding stack or vector database. Cosine similarity runs in process over the tenant's templates. |
| D11 | Tag matching is config-based: per-template `match: all | any` (default `all`), highest `priority` wins, then `template_id`. | Deterministic and easy to override per template. |
| D12 | Mongo is the source of truth after the YAML config is seeded; edits apply on restart or admin reload, like the tagging service. | Consistent with existing services. |
| D13 | Fallback config: `message` optional (absent = off); when present, `on_no_match`, `on_unfilled_template`, `on_llm_error` toggle each case independently. `on_llm_error` covers provider/tool/loop/structured-output failures. | User asked for independent on/off per case. |
| D14 | Templates carry `format: text | html`. HTML templates are returned with `format: html`; the connector writes valid HTML for Gmail/Outlook. | Template authors decide the format; connector handles MIME/Graph formatting. |
| D15 | `{{name}}` placeholders; the LLM returns structured output `{ body, missing_placeholders }` via LangChain `response_format`. | Deterministic detection of unfilled placeholders without a validator node. |
| D16 | Agent loop uses LangChain/LangGraph `create_agent`; tool loop bounded by `max_tool_rounds`; structured output via Pydantic `response_format`. | Minimal custom code; prebuilt agent is the standard LangGraph agent loop. |

---

## 10. Implementation notes (pending code)

- Use the same project conventions as `email-tagging` and `email-connector`:
  async FastAPI, async PyMongo (`AsyncMongoClient`), settings from env,
  `X-API-Key` auth (`API_KEY` / `ADMIN_API_KEY`), `GET /health` unauthenticated,
  no IDs in URL paths, `.env`-driven provider keys
  (`GEMINI_API_KEY`, `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`).
- Collections (env-configurable names): `tenants`, `templates`,
  `tool_registry`, `runs` (exact names and indexes decided during build).
- Seed flow: tenant config (YAML/JSON) → Mongo; computes scenario embeddings
  with the configured embedding API; tools seeded separately from code.
- Admin routes parallel the tagging service: upsert tenant config, reload,
  delete, list; prompt/template edits apply on reload.
- OpenAI and Gemini provide embeddings APIs; Anthropic does not, so the
  embedding provider accepts `gemini` or `openai`.

---

## 11. Remaining questions

None blocking. No additional inputs are needed from the user to start the
build; provider API keys already used by the tagging service cover drafting and
embeddings.
