<p align="center">
  <img src="https://img.shields.io/badge/Python-3.12%2B-3776AB?style=for-the-badge&logo=python&logoColor=white" alt="Python 3.12+" />
  <img src="https://img.shields.io/badge/FastAPI-async-009688?style=for-the-badge&logo=fastapi&logoColor=white" alt="FastAPI" />
  <img src="https://img.shields.io/badge/LangGraph-agent%20loop-1C3C3C?style=for-the-badge&logo=langgraph&logoColor=white" alt="LangGraph" />
  <img src="https://img.shields.io/badge/MongoDB-source%20of%20truth-47A248?style=for-the-badge&logo=mongodb&logoColor=white" alt="MongoDB" />
  <img src="https://img.shields.io/badge/Docker-port%208000-2496ED?style=for-the-badge&logo=docker&logoColor=white" alt="Docker" />
</p>

<h1 align="center">Email Drafter</h1>

<p align="center">
  <strong>Open-source, self-hosted AI email drafting and auto-reply service: template or free-form replies from tool-using LLM agents.</strong><br/>
  Per-tenant templates · tool registry · draft or send · config-driven · async everywhere
</p>

---

**Most auto-reply tools are one prompt and a hope.** This open-source, self-hosted email drafter treats replies as infrastructure.

A tenant picks **template-based or free-form** generation in a YAML or JSON config. Templates live in MongoDB with tags, a scenario and a scenario embedding, so routing can be deterministic tag matching or cosine similarity. The drafting agent can call user-authored tools from a per-tenant registry to fetch facts, fills template placeholders, and returns a structured result with a target action: **create a draft**, **send a reply**, or **do nothing**.

No Gmail or Outlook code lives here. The separate [Email Connector](https://github.com/Jai-Keshav-Sharma/email-connector) owns provider credentials, thread history, drafts, sending, and loop prevention. It sends a canonical email thread plus tags from the [Email Tagging](https://github.com/Jai-Keshav-Sharma/email-tagging) service to `POST /v1/draft`. This service returns reply text, format, and action.

<p align="center">
  <a href="#why-this-exists">Why</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#quick-start">Quick start</a> ·
  <a href="#your-first-tenant">First tenant</a> ·
  <a href="#draft-an-email">Draft an email</a><br/>
  <a href="#admin-api">Admin API</a> ·
  <a href="#tenant-config">Tenant config</a> ·
  <a href="#templates-and-matching">Templates</a> ·
  <a href="#tools-and-the-agent-loop">Tools &amp; agent</a> ·
  <a href="#project-map">Project map</a> ·
  <a href="#boundaries-and-design-notes">Design notes</a>
</p>

---

## Why this exists

- **Template or free-form, per tenant.** A tenant can enforce a reply structure or let the agent write from scratch. One config controls both.
- **Two ways to pick a template.** Match tags from the tagging service (all or any per template) or rank templates by cosine similarity to the incoming email. Every template stores both signals, so switching method does not require re-seeding.
- **The model fetches its own facts.** Templates have placeholders. The drafting agent calls tools from a per-tenant registry when it needs order, account, or product facts. There is no pre-fetching step.
- **No invented placeholder values.** The model must fill every placeholder or report it missing. Unfilled placeholders trigger the configured fallback or a clean `502`; a reply is never sent with an empty placeholder.
- **Draft or send.** The tenant config sets `delivery: draft | send`. The service returns `action`, and the connector performs the provider operation behind its own safety gates.
- **Mongo is the source of truth.** Tenant config, templates, scenario embeddings, tool registry, and runs live in MongoDB. Startup compiles one runtime per tenant and caches it in memory.
- **Failures are explicit.** Provider, tool, loop, and embedding failures follow the tenant's fallback policy: a configured fallback message when enabled, otherwise `502 drafting_failed` with a stored failed run.

## How it works

```text
                         ┌─────────────────────────────────────┐
   POST /v1/draft ─────▶ │ cached tenant runtime               │
   email thread + tags   │ config · templates · tools · agent  │
                         └─────────────────┬───────────────────┘
                                           │
                 response.mode = template? │
                    ┌──────────────────────┴──────────────────────┐
                    ▼ no                                          ▼ yes
          ┌──────────────────┐                        ┌─────────────────────────┐
          │ free-form prompt │                        │ template matcher        │
          └────────┬─────────┘                        │ tags OR cosine similarity│
                   │                                  └───────────┬─────────────┘
                   │                                   match ─────┤───── no match
                   │                                              ▼          │
                   │                                  ┌──────────────────┐   │
                   │                                  │ fill template    │   │
                   │                                  └────────┬─────────┘   │
                   └──────────────────────┬────────────────────┘             │
                                          ▼                                  ▼
                           ┌─────────────────────────────┐         fallback or action=none
                           │ drafting agent loop          │
                           │ LLM + tenant tools, bounded  │
                           │ structured output:           │
                           │ body + missing_placeholders  │
                           └──────────────┬──────────────┘
                                          ▼
                      { action, mode, format, body, template_id, fallback_reason }
```

A request travels through five small steps:

1. **Find the runtime.** FastAPI reads the tenant's cached runtime by `namespace`.
2. **Route by mode.** `free_form` goes straight to the drafting agent. `template` matches a template first.
3. **Match a template (template mode).** Tags are matched deterministically; similarity embeds subject + latest inbound message and compares with stored scenario vectors in process.
4. **Generate.** The LangGraph agent loop runs the LLM with the tenant's enabled tools, bounded by `max_tool_rounds`. It returns `{ body, missing_placeholders }`.
5. **Resolve and store.** Code checks placeholders, applies the fallback policy, stores the run, and returns the reply or a `502`.

There is no separate validator node. The deterministic checks are the similarity threshold, tag rules, and placeholder completeness.

## Quick start

### Run it locally

You need Python 3.12+, [uv](https://docs.astral.sh/uv/), a MongoDB instance, and any provider API keys used by your tenants.

```bash
git clone https://github.com/Jai-Keshav-Sharma/email-drafter.git
cd email-drafter
uv sync
cp .env.example .env   # fill in the values
uv run uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Open [http://localhost:8000/docs](http://localhost:8000/docs). Click **Authorize** in Swagger and paste `API_KEY` for `/v1/*` or `ADMIN_API_KEY` for `/admin/*`.

On startup, the app connects to Mongo, ensures indexes, loads every stored tenant, and caches its runtime. If Mongo is unreachable, startup fails fast instead of serving a broken app.

`GET /health` returns `{"status": "ok"}` without a key, for container and orchestrator liveness probes. It does not touch Mongo or providers, so a slow dependency cannot mark a healthy process as dead.

### Or run it in a container

```bash
docker build -t email-drafter .
docker run --name email-drafter --env-file .env -p 8000:8000 email-drafter
```

The container exposes port `8000`, runs as a non-root user, and starts a single uvicorn worker (the tenant cache is per process). `.env` is not baked into the image; `--env-file .env` supplies the configuration at runtime.

> [!NOTE]
> `MONGODB_URI` must be reachable from inside the container. For Docker Desktop on the host machine, that usually means using `host.docker.internal` in the URI; in a compose/Kubernetes setup, use the Mongo service name.

> [!IMPORTANT]
> Keep values in `.env` unquoted. Local dotenv parsing strips quotes, but `docker run --env-file` does not, so `MONGODB_URI="..."` reaches the container with literal quotes and fails URI parsing.

Run the tool seeder inside the container with:

```bash
docker exec email-drafter python scripts/seed_tools.py --namespace acme-ecom
```

### Environment variables

| Variable | Required | Purpose |
|---|---|---|
| `MONGODB_URI` | Yes | MongoDB connection URI. |
| `API_KEY` | Yes | Key for `X-API-Key` on `/v1/*` routes. |
| `ADMIN_API_KEY` | Yes | Key for `X-API-Key` on `/admin/*` routes. |
| `MONGODB_DB` | No (`email_drafter`) | Mongo database name. |
| `OPENAI_API_KEY` | Provider-dependent | Required when a tenant uses `openai` for drafting or embeddings. |
| `ANTHROPIC_API_KEY` | Provider-dependent | Required when a tenant uses `anthropic` for drafting. |
| `GEMINI_API_KEY` | Provider-dependent | Required when a tenant uses `gemini` for drafting or embeddings. |
| `LANGSMITH_TRACING` | No | Set `true` to enable LangSmith tracing. |
| `LANGSMITH_API_KEY` | Required when tracing | LangSmith API key. |
| `LANGSMITH_PROJECT` | No (`default`) | LangSmith project name. |
| `LANGSMITH_ENDPOINT` | No | Override the LangSmith endpoint (for example the EU region). |

Collection names are configurable via `MONGODB_TENANTS_COLLECTION`, `MONGODB_TEMPLATES_COLLECTION`, `MONGODB_TOOLS_COLLECTION`, and `MONGODB_RUNS_COLLECTION` (defaults: `tenants`, `templates`, `tool_registry`, `runs`).

### Tracing (optional)

Tracing is environment-only: LangChain/LangGraph attach the LangSmith tracer, so no code changes are needed. Add these to `.env`:

```bash
LANGSMITH_TRACING=true
LANGSMITH_API_KEY=lsv2_...
LANGSMITH_PROJECT=email-drafter
```

The app loads `.env` into the process environment at startup, so the normal run command picks them up; Docker gets the same variables through `--env-file .env`. Restart the server, and each `POST /v1/draft` appears as a trace containing the tenant graph, agent loop, tool calls, model calls, and embedding calls.

> [!WARNING]
> Traces include full prompts, email bodies, tool results, and model outputs. Keep tracing off for real customer mail unless that data may leave your infrastructure; a self-hosted open-source tracer is the alternative.

---

## Your first tenant

Tenant setup has three parts: the config file (which carries instructions and templates), the tool registry, and a reload.

> [!TIP]
> The included [examples/acme-ecom.yaml](examples/acme-ecom.yaml) uses Gemini (`gemini-3.5-flash-lite` for drafting and `gemini-embedding-2` for embeddings). Set `GEMINI_API_KEY`, or edit the `drafting` and `embedding` providers in the YAML to match the keys you have.

### 1. Create the tenant

```bash
curl -sS -X POST http://localhost:8000/admin/tenants \
  -H "X-API-Key: $ADMIN_API_KEY" \
  -H "Content-Type: application/yaml" \
  --data-binary @examples/acme-ecom.yaml
```

```json
{
  "namespace": "acme-ecom",
  "config_version": 1,
  "status": "loaded",
  "error": null
}
```

Saving the tenant validates the config, computes a scenario embedding for every template, stores the tenant and templates in MongoDB, and compiles the tenant runtime. If the embedding API fails, nothing is saved and the route returns `502 embedding_failed`.

### 2. Seed tool registry entries

```bash
uv run python scripts/seed_tools.py --namespace acme-ecom
```

```text
insert  tool 'lookup_order_status' handler=lookup_order_status
Seeded namespace='acme-ecom': inserted=1 skipped=0. Reload the tenant to apply new tools.
```

The seeder reads the tools registered in `app/tools`, creates only the registry entries that do not exist for that tenant, and skips existing entries so hand edits are safe. The example tool reads [examples/sample_orders.json](examples/sample_orders.json).

### 3. Reload the tenant

```bash
curl -sS -X POST http://localhost:8000/admin/tenant/reload \
  -H "X-API-Key: $ADMIN_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"namespace": "acme-ecom"}'
```

```json
{
  "namespace": "acme-ecom",
  "config_version": 1,
  "status": "loaded",
  "error": null
}
```

The tenant runtime now includes the tool registry entries. From here, MongoDB is the source of truth.

---

## Draft an email

The request is the canonical thread shape used by the tagging service, plus `tags` from the tagging response:

```bash
curl -sS -X POST http://localhost:8000/v1/draft \
  -H "X-API-Key: $API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "namespace": "acme-ecom",
    "source": "gmail",
    "mailbox": "support@acme.com",
    "message_id": "msg-order-1",
    "thread_id": "thread-order-1",
    "subject": "Where is my order 1234?",
    "messages": [
      {
        "message_id": "msg-order-1",
        "internet_message_id": "<msg-order-1@example.com>",
        "from": { "name": "Daniel", "email": "daniel@example.com" },
        "to": [ { "name": "Acme Support", "email": "support@acme.com" } ],
        "sent_at": "2026-12-18T10:00:00Z",
        "body_text": "Hi, I am Daniel. Can you tell me where my order 1234 is?"
      }
    ],
    "tags": [ { "tag": "product_issue", "confidence": 0.96 } ]
  }'
```

```json
{
  "run_id": "a67b65a988d447b08272c4008dce78c3",
  "action": "draft",
  "mode": "template",
  "format": "text",
  "template_id": "order_status_reply",
  "body": "Hi Daniel,\n\nThanks for checking in about order 1234. Order 1234 has shipped with UPS and should arrive by December 20.\n\nBest,\nAcme Support",
  "missing_placeholders": [],
  "fallback_reason": null
}
```

The agent called `lookup_order_status` with `{"order_id": "1234"}`, filled the template placeholders, and returned the body.

If no template matches and fallback is enabled, the reply is the configured fallback message:

```json
{
  "run_id": "1c3bf2b982174bb589ba5b53ba42b750",
  "action": "draft",
  "mode": "fallback",
  "format": "text",
  "template_id": null,
  "body": "Thanks for reaching out. Our team will get back to you shortly.",
  "missing_placeholders": [],
  "fallback_reason": "no_match"
}
```

If no template matches and `on_no_match` is off, the service returns `action: "none"`, `mode: "none"`, and `body: null`.

For an HTML template, `format` is `"html"` and `body` is the HTML fragment with placeholders filled, for example:

```json
{
  "action": "draft",
  "mode": "template",
  "format": "html",
  "template_id": "product_inquiry_reply",
  "body": "<p>Hi Daniel,</p>\n<p>Thanks for your interest in the X200 battery pack. A member of our team will follow up shortly with more details.</p>\n<p>Best,<br>Acme Support</p>"
}
```

The connector writes HTML bodies as HTML (Gmail `text/html` MIME part; Outlook draft body `contentType: "Html"`).

### In Gmail

The [connector](https://github.com/Jai-Keshav-Sharma/email-connector) renders and delivers the returned reply. With `action: draft`, the reply is staged in the thread for review:

![Gmail thread with a product_inquiry label and a generated reply draft](docs/screenshots/gmail-draft-reply.png)

With `action: send`, the reply is delivered in the same thread; the inbound message can carry several tags at once:

![Gmail thread with payment_issue, product_issue, and quality_issue labels and a sent reply](docs/screenshots/gmail-sent-reply.png)

A few things worth knowing:

- `action` is `draft` or `send` from `response.delivery` whenever a body is produced (including fallback); it is `none` when no reply is produced.
- `mode` is `template`, `free_form`, `fallback`, or `none`.
- `format` is `text` or `html`; fallback and `none` are always `text`.
- `missing_placeholders` lists unfilled template placeholders when fallback was triggered by placeholders; otherwise it is empty.
- `fallback_reason` is `no_match`, `unfilled_placeholders`, or `llm_error` for fallback replies, otherwise `null`.
- Every request stores a run in `runs` with the full thread, tags, response config, selected template, tool calls, output, timings, and any error.
- `messages` is structured (addresses, timestamps, `body_text`, optional `body_html`) so the model can tell speakers and message order apart. Nothing is trimmed, cleaned, or guessed here.
- Allowed `source` values are `gmail`, `outlook`, and `other`. `tags` may be an empty list.

---

## Admin API

All admin routes use `X-API-Key: <ADMIN_API_KEY>`. IDs stay in JSON bodies, never in URL paths.

| Route | Body | What it does |
|---|---|---|
| `POST /admin/tenants` | Tenant config as JSON or YAML | Creates or updates the tenant, increments `config_version`, embeds every template scenario, replaces the tenant's templates, and attempts a runtime build. Hot-swaps the cache on success. Invalid JSON/YAML or invalid config returns `400 invalid_tenant_config`; embedding failure returns `502 embedding_failed` and saves nothing. |
| `POST /admin/tenant/reload` | `{"namespace": "..."}` | Rebuilds that tenant from its stored config, current template documents, and enabled tool registry entries. Re-embeds templates whose scenario text or embedding model changed. Missing tenant returns `404 tenant_not_found`. |
| `POST /admin/reload` | none | Rebuilds all tenants and prunes cached runtimes whose tenant docs no longer exist. Returns an array of build results. |
| `POST /admin/tenant/delete` | `{"namespace": "..."}` | Deletes the tenant document and unloads its cached runtime. Templates, tool registry entries, and run history stay in Mongo. Returns `{"namespace": "...", "deleted": true}`; `404` if it did not exist. |
| `GET /admin/tenants` | none | Lists tenant documents sorted by namespace, each with `status` and `active_config_version` from the in-memory cache (`null` when nothing is loaded). |

Build results (from create, update, and reload) have the shape `{"namespace", "config_version", "status", "error"}`.

A failed build after the config is saved marks the tenant `status: "error"` and returns `200` with the error text, because the config is stored. The last-known-good runtime keeps serving traffic until a later build succeeds. A failed reload does not unload the previous runtime.

## Error envelope

Every error — auth, validation, not found, and drafting failures — uses one envelope:

```json
{
  "error": {
    "code": "drafting_failed",
    "message": "Drafting failed",
    "run_id": "a67b65a988d447b08272c4008dce78c3"
  }
}
```

| Status | Code | When |
|---|---|---|
| `400` | `invalid_tenant_config` / `bad_request` | Admin config body is bad JSON/YAML or fails tenant schema validation. |
| `401` | `unauthorized` | Missing or wrong `X-API-Key` (also sends `WWW-Authenticate: APIKey`). Missing and wrong keys get the same generic message. |
| `404` | `tenant_not_found` / `not_found` | Tenant is not loaded for `/v1/draft`, does not exist for admin reload/delete, or the route is unknown. |
| `405` | `method_not_allowed` | Wrong HTTP method. |
| `422` | `validation_error` | Request model validation failed; message lists `field.path: reason` entries. |
| `502` | `embedding_failed` | Template scenario embeddings could not be computed during `POST /admin/tenants`; nothing was saved. |
| `502` | `drafting_failed` | Agent, provider, tool, loop, timeout, or template failure with fallback disabled for that case, or an unfilled placeholder with fallback disabled. A failed run is stored with the same `run_id` and the error detail; the provider error text stays in the run and server logs. |

`run_id` is `null` except on `502 drafting_failed` and successful `/v1/draft` responses.

## Tenant config

A tenant is a YAML or JSON document keyed by `namespace`:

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
    similarity_threshold: 0.6  # tune for your embedding model
  max_tool_rounds: 5
  fallback:
    message: "Thanks for reaching out. Our team will get back to you shortly."
    on_no_match: true
    on_unfilled_template: true
    on_llm_error: true

instructions:
  system_prompt: |
    You are the support assistant for Acme Ecom. Match the brand voice:
    warm, concise, and plain-spoken. Never invent prices, availability, order
    facts, or policies.
  examples:
    - "Customer: Where is my order 1234? / Reply: Hi Daniel, thanks for checking in. Order 1234 has shipped with UPS and should arrive by December 20."

templates:
  - id: order_status_reply
    format: text              # text | html
    match: all                # all | any (tag matching)
    tags: [product_issue]
    scenario: "Customer asks about the status, shipment, or delivery of an existing order."
    priority: 0
    body: |
      Hi {{customer_name}},

      Thanks for checking in about order {{order_id}}. {{order_status}}

      Best,
      Acme Support
```

The full two-template example (one text, one HTML) is in [examples/acme-ecom.yaml](examples/acme-ecom.yaml).

- `response.mode` selects `template` or `free_form`.
- `response.delivery` selects the returned `action`: `draft` or `send`.
- `response.template_matching.method` selects `tags` or `similarity`.
- `response.max_tool_rounds` bounds the agent loop (default `5`).
- `embedding.provider/model` embeds template scenarios at upsert and reload, and embeds incoming email for similarity matching. The same model is used on both sides.
- `instructions.system_prompt` carries brand voice and rules; `instructions.examples` are few-shot examples of tone and expected replies.
- `template mode` requires at least one template. `free_form` mode may have none.
- Template and tag names are validated. Template bodies must contain at least one valid `{{placeholder}}`; malformed placeholder braces or names fail config validation.
- Upload the same body as `application/json` or `application/yaml`; both carry the same schema.

### Fallback policy

`response.fallback` is optional. If it is absent, fallback is off for every case. If `message` is present, each case has its own default-on flag:

| Case | Flag on (default) | Flag off |
|---|---|---|
| No confident template match | Return fallback message (`mode: fallback`, `fallback_reason: no_match`, `action: delivery`) | Return `action: none`, `mode: none`, `body: null` |
| Template placeholders unfilled | Return fallback message (`fallback_reason: unfilled_placeholders`, `missing_placeholders` lists the unfilled names) | `502 drafting_failed` with failed run stored |
| LLM/provider/tool/loop/timeout/structured-output/embedding failure | Return fallback message (`fallback_reason: llm_error`) | `502 drafting_failed` with failed run stored |

Fallback replies are plain text and carry the tenant's `delivery` action, so `delivery: send` sends the fallback too when allowed. Turn `on_no_match` off if you only want to auto-send generated replies.

## Templates and matching

Template documents live in the `templates` collection, keyed by `(namespace, template_id)`. Each document stores:

- `template_id`, `format` (`text` | `html`), `body` with `{{placeholder}}` tokens
- `tags` and `match` (`all` | `any`)
- `scenario` text for similarity matching
- `embedding`, `embedding_model`, and `embedded_scenario` (the text that was embedded)
- `priority` for ordering

Matching rules:

- **Tags method:** deterministic. `match: all` requires every template tag to be among the email's tags; `match: any` requires at least one. The highest `priority` wins; ties break by `template_id`.
- **Similarity method:** the incoming text is `"Subject: <subject>\n\n<latest inbound body_text>"` (or just the body when the subject is empty). The latest inbound message is the last message whose `from` address is not the request mailbox. Templates scoring at or above `similarity_threshold` are candidates; the highest cosine similarity wins, then `priority`, then `template_id`. Cosine similarity runs in process; there is no vector database.
- **Placeholders:** the agent receives the template body and must return the complete body plus any placeholders it could not fill. Code also checks the returned body for leftover `{{...}}` tokens. Any missing placeholder follows the unfilled-template fallback rule.
- **HTML templates:** the agent is instructed to preserve every tag, attribute, and layout detail and return valid HTML. The response sets `format: "html"`; provider formatting belongs to the connector.
- **Switching methods:** every template always stores tags, scenario, and an embedding, so changing `template_matching.method` only needs a config update. Explicit tenant reload re-embeds templates whose `scenario` or embedding model changed. Startup uses the stored vectors without calling the embedding API.
- **Editing in Mongo:** body and tag edits apply on the next reload without re-embedding. Scenario edits are picked up on reload, which re-embeds the changed templates.

## Tools and the agent loop

Tools are code in this repository, not definitions in the tenant config. A tool handler is an async Python function registered with `@tool`:

```python
# app/tools/example.py
from app.tools.base import tool

@tool(
    name="lookup_order_status",
    description="Look up the current status of a customer order by order ID.",
    parameters={
        "type": "object",
        "properties": {
            "order_id": {"type": "string", "description": "The order ID, for example 1234."}
        },
        "required": ["order_id"],
    },
)
async def lookup_order_status(order_id: str) -> dict:
    ...
```

Add the module to the imports in `app/tools/__init__.py` so it registers at startup. Then seed it into a tenant:

```bash
uv run python scripts/seed_tools.py --namespace acme-ecom
```

Registry documents in `tool_registry` are keyed by `(namespace, name)` and store `description`, `parameters` (JSON schema), `handler` (Python function name), and `enabled`. Seeding inserts missing entries and skips existing ones. Edit description, parameters, or `enabled` in Mongo, then reload the tenant. Setting `enabled: false` removes the tool from that tenant's agent without deleting the handler.

At runtime:

- Enabled registry entries are resolved to code handlers and wrapped as LangChain tools. A registry entry pointing at a missing handler fails the tenant build with a clear error instead of silently dropping the tool.
- The drafting agent is built with `create_agent` (a compiled LangGraph graph) and `response_format` set to the Pydantic `DraftResult { body, missing_placeholders }`. It calls tools itself from their names, descriptions, and parameter schemas; there is no pre-fetching step.
- The loop is bounded by `response.max_tool_rounds` through the agent graph's recursion limit (two graph steps per tool round plus room for the initial and final model calls), and by a 120-second wall-clock timeout. Exceeding either is an `llm_error`.
- Transient provider failures are retried by the model client before surfacing as an `llm_error`.
- A tool handler exception propagates instead of becoming a fabricated tool result, so it surfaces as an `llm_error`; the run stores the tool call with its error and the tenant fallback policy decides between fallback message and `502`. Invalid tool arguments are returned to the model as a tool error so it can retry within the loop bound.
- Tool calls (name, arguments, result, error, duration) are recorded in the run through a per-request context, so concurrent requests stay isolated.
- Keep tool handlers read-only or idempotent where possible; the model chooses when and how often to call them within the loop bound.

## Providers

| Provider | Drafting | Embeddings | Environment key |
|---|---|---|---|
| `gemini` | Yes | Yes | `GEMINI_API_KEY` |
| `openai` | Yes | Yes | `OPENAI_API_KEY` |
| `anthropic` | Yes | No | `ANTHROPIC_API_KEY` |

Drafting uses LangChain's `init_chat_model` with structured output. Embeddings use LangChain's `init_embeddings` via provider APIs; there is no local embedding model in v1. Model strings are passed through to the provider integration. A similarity threshold depends on the embedding model, so calibrate it against your own templates and emails.

## Project map

| Area | Files | What lives there |
|---|---|---|
| API | `app/main.py`, `app/routes.py`, `app/auth.py`, `app/errors.py` | FastAPI lifespan, routers, health probe, API-key guards, standard error envelope. |
| Config & data | `app/settings.py`, `app/schemas.py`, `app/tenant_config.py`, `app/db.py` | Env settings, canonical request/response models, tenant YAML/JSON validation, async Mongo client and indexes. |
| Drafting core | `app/graph.py`, `app/outcomes.py`, `app/agent.py`, `app/tenant_registry.py` | Tenant LangGraph pipeline, fallback/action resolution, drafting agent build and bounded run, in-memory runtime cache with seeding, reload, and version tracking. |
| Templates & embeddings | `app/templates.py`, `app/placeholders.py`, `app/embeddings.py`, `app/prompts.py` | Template document mapping, placeholder validation/detection, tag and cosine matching, incoming-text selection, API embeddings, prompt building and email formatting. |
| Tools | `app/tools/base.py`, `app/tools/example.py`, `app/tools/runtime.py`, `scripts/seed_tools.py` | Code tool catalog, example order lookup tool, registry-to-tool resolution with per-request call recording, idempotent seeder. |
| Setup & ops | `examples/acme-ecom.yaml`, `examples/sample_orders.json`, `Dockerfile`, `.dockerignore` | Example tenant, sample order data for the example tool, production-focused container image. |
| Design | `DESIGN.md` | The full design record: flows, schemas, decisions, and boundaries. |

## Boundaries and design notes

- **One worker per process/container.** Tenant runtimes are cached in process memory, so run one uvicorn worker and scale by running more containers. In a multi-container deployment, call `POST /admin/tenant/reload` on the container that needs the update (or restart it).
- **Last-known-good stays live.** A failed rebuild marks the tenant `status: "error"` in Mongo, but the previous cached runtime keeps serving until a successful build replaces it.
- **Embedding failures during upsert save nothing.** Config, templates, and embeddings are written only after all scenario embeddings succeed, so Mongo never holds a half-seeded tenant from that route.
- **No provider code here.** Gmail/Outlook OAuth, fetching, normalization, draft creation, sending, loop prevention, and HTML/plain-text MIME formatting belong to the [Email Connector](https://github.com/Jai-Keshav-Sharma/email-connector). This service only knows canonical request fields and returns `action`, `format`, and `body`.
- **Tagging stays separate.** The [Email Tagging](https://github.com/Jai-Keshav-Sharma/email-tagging) service turns threads into tags; this service consumes those tags for template routing and prompt context.
- **No validator node.** The only post-generation checks are deterministic: local placeholder detection and configured fallback flags.

---

<p align="center">
  <sub>FastAPI · LangGraph · LangChain · MongoDB · uv · Docker</sub><br/>
  <sub>Curious why something is built this way? <a href="DESIGN.md">DESIGN.md</a> has the decisions, trade-offs, and alternatives that were left on the table.</sub>
</p>
