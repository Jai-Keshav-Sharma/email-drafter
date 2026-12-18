# Email Drafter — Design Notes

Status: **design draft — decisions captured, open questions at the end.**
Last updated: 2026-12-18
Purpose: capture every agreed decision so nothing is lost between sessions.

---

## 1. Goal

Self-hosted, open-source email drafting / reply service. The connector sends a
canonical email thread plus its tags, and this service returns a reply (or a
fallback message) that the connector either saves as a provider draft or sends.

- Framework: **FastAPI**, **LangGraph**, **Python** (async everywhere).
- Store: **MongoDB** only. No Redis or message broker.
- Separate repository and separate deployable, shaped like the tagging service.
- Called synchronously over HTTP by the email connector. No credentials for
  Gmail or Microsoft Graph live here.
- First-class provider is `gemini-3.5-flash-lite` in examples.

---

## 2. System boundary

```text
inbound mail
   │
   ▼
email-connector ──▶ email-tagging ──▶ tags
   │
   ├──▶ email-drafter (this service) ──▶ { action, draft }
   │
   ▼
Gmail / Outlook:
   action=draft  → create draft in the thread
   action=send   → send reply in the thread
```

The connector owns provider OAuth credentials, fetching, normalization,
creating drafts, sending, loop prevention (skip automated/bulk/self mail, one
auto-reply per inbound message), and idempotency. This service only decides
what to write and whether the result is intended to be a draft or a send.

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
                │      match templates by tags                        │
                │                                                     │
                └── template_matching.method = similarity             │
                       rank templates by cosine similarity            │
                              │                                       │
                              ├── confident match → load template ────┤
                              │                                       │
                              └── no match → no output / fallback     │
                                                                      ▼
                                            drafting agent (LLM + tools loop)
                                              • free-form or fills template
                                                placeholders
                                              • calls tools from the tenant's
                                                tool registry as needed
                                              • template placeholders that
                                                cannot be filled → fallback
                                                                      │
                                                                      ▼
                                                              final output
```

There is **no validator node**. The only checks are deterministic and local:
the similarity threshold, and whether all template placeholders were filled.

---

## 4. Tenant configuration

Tenant configuration is a YAML/JSON file in the repository (example lives in
`examples/`), seeded into MongoDB under the tenant's `namespace`. It contains
the response decisions, instructions, prompts, and templates. Tools are the
exception: tools are code (see §6) and are seeded separately.

Draft schema:

```yaml
namespace: acme-ecom

drafting:
  provider: gemini
  model: gemini-3.5-flash-lite

response:
  mode: template              # template | free_form
  delivery: draft             # draft | send
  template_matching:
    method: tags              # tags | similarity
    similarity_threshold: 0.8
  no_match: fallback          # none | fallback
  fallback_message: "Thanks for reaching out. Our team will get back to you shortly."
  max_tool_rounds: 5

instructions:
  system_prompt: |
    You are the support assistant for Acme Ecom. Match the brand voice:
    warm, concise, never invent prices, availability, or order facts.
  examples:
    - "Customer: Do you have the X200 in stock? / Reply: ..."

templates:
  - id: product_inquiry_reply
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
- `response.delivery` selects whether the result is a draft or a send.
- `response.template_matching.method` selects tag-based or similarity-based
  template fetching.
- Every template stores both its `tags` and its `scenario` text (plus the
  scenario embedding for similarity matching), so the matching method can be
  switched without re-seeding templates.
- `tags` is a list of tags from the tagging service. Template matching reads
  the tags sent by the connector in the request.

---

## 5. Templates

Templates live in MongoDB per tenant in a `templates` collection (name
configurable). Each template has:

- `namespace`, `template_id`, `body` with `{{placeholder}}` placeholders
- `tags` used for tag-based matching
- `scenario` text for similarity matching, plus its stored embedding vector
- `priority` for ordering when more than one template matches

Matching:

- **Tags method:** deterministic match on the email's tags.
- **Similarity method:** compare the incoming scenario against stored template
  scenario embeddings with cosine similarity; only a match at or above
  `similarity_threshold` is confident.

Behavior:

- If there is no confident template match, `response.no_match` decides between
  returning no draft (`none`) or returning `fallback_message`.
- On the template path, the LLM is instructed to fill the template's
  placeholders from the email context and from tool results, and return the
  filled body.
- If any placeholder cannot be filled, the output is the fallback message (the
  draft is not sent with empty or invented placeholders).

---

## 6. Agent loop and tools

- The drafting LLM is an agent loop. It receives the email context, tags, and
  the tool registry entries available to the tenant.
- Tools are chosen and called by the model during the loop based on their
  names, descriptions, and parameter schemas. There is **no separate
  pre-fetching step** before the LLM call.
- Tools are user-authored Python in this repository, then seeded into the
  per-tenant `tool_registry` collection in MongoDB. A registry entry holds the
  tool name, description, parameter schema, and a handler name reference; the
  handler itself must exist in code. Config files cannot define tools.
- Seed script: `scripts/seed_tools.py` validates that each seeded handler
  exists in the code registry before writing the tenant's entries.
- The loop is bounded by `response.max_tool_rounds`.

---

## 7. Delivery: draft vs send

Both modes are supported by the same flow:

- `delivery: draft` — the connector creates a draft in the thread. A human
  reviews and sends it.
- `delivery: send` — the connector sends the reply in the thread through its
  send gate (loop prevention, idempotency, one auto-reply per inbound message,
  `Auto-Submitted: auto-replied`).

The drafter returns the reply text and the delivery action; the connector
performs the provider operation. Both paths stay seamless from the user's point
of view because only the final provider call differs.

---

## 8. Output contract (draft)

```json
{
  "run_id": "...",
  "action": "draft",
  "mode": "template",
  "template_id": "product_inquiry_reply",
  "body": "Hi Daniel, ...",
  "fallback": false
}
```

- `mode` is `template`, `free_form`, or `fallback`.
- When `no_match: none` and nothing is generated, the response indicates that no
  reply was produced (exact shape to be finalized).
- Runs store the email context, tags, mode, template used, tool calls, and the
  final output for audit and debugging.

---

## 9. Decisions

| # | Decision | Rationale / notes |
|---|---|---|
| D1 | Templates live in Mongo with scenario text and an embedding vector. Per-tenant config chooses tag-based or cosine-similarity template fetching. | Enables both deterministic tag routing and scenario-level matching without re-seeding. |
| D2 | Tenant config chooses `template` or `free_form` generation. In template mode, no confident match means either no generation or the configured fallback message. | User controls behavior per tenant; no silent guessing. |
| D3 | Templates require placeholders. The LLM fills them from email context or tool results. If a placeholder cannot be filled, the draft falls back to the fallback message. | Prevents missing or invented facts from being emitted. |
| D4 | The LLM runs an agent loop and calls tools itself. No pre-fetching step. | Tools are chosen from their descriptions at generation time. |
| D5 | No validator node. | Not needed; deterministic checks cover template match threshold and placeholder completeness. |
| D6 | Both draft creation and send are supported and configurable by the user; both will be exercised. | Connector executes the chosen action. |
| D7 | A repo config file holds response decisions, instructions, prompts, and templates. Tools are code in the repo, seeded into the per-tenant `tool_registry` collection. | Tools cannot be defined by config alone. |
| D8 | Continue the established split: connector owns provider credentials, sending, loop prevention, and idempotency; this service is a synchronous HTTP dependency with Mongo as its only store. | Matches the tagging and connector architecture. |

---

## 10. Open questions

1. **Where `delivery: draft | send` is honored.** Proposed: this service's
   tenant config decides, returns `action`, and the connector executes it while
   keeping its own send gates. Confirm.
2. **Prompts/templates source of truth after seeding.** Proposed: the YAML is
   the seed file, MongoDB is the source of truth after seeding; edits in Mongo
   apply on reload, like the tagging service. Confirm whether templates and
   prompts should also be editable through the admin API.
3. **Embedding provider/model.** Which provider/model creates scenario
   embeddings and incoming-email embeddings? API-based (same provider family as
   the LLM) or a local model? What text represents an incoming email: subject +
   latest message, or the whole thread?
4. **Tag matching rule.** Should a template match require all of its tags, any
   one tag, or a per-template `match: all | any` setting? When several
   templates match, confirm tie-breaking by `priority`.
5. **Agent loop limits and failures.** Confirm `max_tool_rounds` default, and
   what happens on tool error or loop exhaustion: fallback message, no output,
   or an HTTP error (e.g. `502`, consistent with the tagging service).
6. **Fallback behavior for unfilled placeholders.** Confirm the same
   `fallback_message` is used for both "no template match" and "placeholder
   could not be filled", and whether fallback can be disabled for both.
7. **Placeholder syntax and template output.** Proposed: `{{name}}` in template
   bodies; the LLM returns structured output (final body plus which placeholders
   it could not fill). Confirm.
8. **HTML body support.** Is v1 plain-text only, or should templates optionally
   carry HTML as well as text?
