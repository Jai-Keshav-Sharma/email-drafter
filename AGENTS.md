# Agent Guide — Email Drafter

Read `README.md` and `DESIGN.md` before changing behavior. This file is a quick
orientation; the README is the API/config reference.

## What this repo owns

- Multi-tenant drafting and auto-reply generation service using FastAPI,
  LangGraph/LangChain, and MongoDB.
- Drafting tenant config, templates, scenario embeddings, template matching
  (tags or cosine similarity), fallback policy, tool registry, and agent runs.
- `POST /v1/draft` canonical request handling and the draft response:
  `run_id`, `action` (`draft` | `send` | `none`), `mode`, `format`,
  `template_id`, `body`, `missing_placeholders`, `fallback_reason`.
- Versioned runtime builds and tenant cache.

It does **not** hold provider credentials, call Gmail/Outlook, create drafts,
send replies, or own reply gates/idempotency. The connector performs delivery
based on `action`; `response.delivery` in tenant config is `draft` or `send`.

## Local workspace links

- Sibling docs: `../email-connector/README.md`,
  `../email-tagging/README.md`, `../control-plane/DESIGN.md`,
  `../control-plane/INTEGRATIONS.md`, and root `../AGENTS.md`.
- Upstream: <https://github.com/Jai-Keshav-Sharma/email-drafter>

## Run and test

```bash
uv sync
uv run uvicorn app.main:app --host 0.0.0.0 --port 8000
uv run python scripts/seed_tools.py --namespace acme-ecom
uv run --frozen pytest -q
```

- The local three-service layout uses host port `8002` for this service; its
  own quick start and container expose port `8000`.
- Tests live in `tests/` (`pytest` / `pytest-asyncio`; `uv run --frozen pytest -q`
  currently passes).
- `GET /health` is unauthenticated and returns `{"status": "ok"}`.
- `/v1/*` uses `X-API-Key: <API_KEY>`; `/admin/*` uses
  `X-API-Key: <ADMIN_API_KEY>`.
- One uvicorn worker per process/container because tenant runtimes are cached
  in process memory.

## Config and data

- Default Mongo DB: `email_drafter`; collections: `tenants`, `templates`,
  `tool_registry`, `runs` (names configurable via env).
- Tenant config includes drafting/embedding provider/model, response mode,
  delivery, template matching, max tool rounds, optional fallback, instructions,
  and templates. `POST /admin/tenants` accepts JSON or YAML, embeds template
  scenarios, replaces the tenant's templates, and builds the runtime.
- `POST /admin/tenants` computes template embeddings before writing; an
  embedding failure returns `502 embedding_failed` and saves nothing.
- Tool handlers are Python code registered in `app/tools`; registry entries
  are seeded with `scripts/seed_tools.py --namespace <namespace>` and store
  description, parameters, handler name, and `enabled`. There is currently no
  HTTP admin CRUD API for the tool registry; edit registry entries in MongoDB
  and reload the tenant.
- Run records store the full thread, tags, drafting/response config, selected
  template, tool calls, output, timings, and errors. There are currently no
  admin endpoints for listing runs or aggregates; see
  `control-plane/INTEGRATIONS.md`.

## Rules

- Keep all provider/mailbox code out of this repo; it only knows canonical
  request fields and returns draft output.
- Update `README.md` and/or `DESIGN.md` when changing API shapes, config
  fields, templates/tools behavior, env vars, or error semantics.
- Keep docs/examples aligned with repository conventions: use
  `gemini-3.5-flash-lite` for drafting and `gemini-embedding-2` for embeddings
  in examples; avoid model-limitation, free-tier, or testing-rationale
  commentary.
- Never print, copy, or commit `.env` contents. Use `.env.example`.
- Add or update tests for behavior changes and keep `uv run --frozen pytest -q`
  passing.
- Short commit messages, no LLM/assistant attribution.
