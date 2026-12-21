# Catering Proposal AI Agent

An AI-assisted catering sales-proposal platform that produces source-backed,
human-reviewed draft proposals. The system must never guess prices, menus,
venue requirements, or other business facts.

## Current status

Phases 1–4 establish the Python foundation, source-backed database schema,
local-only five-service Docker runtime, and strict local catalog ingestion.
The bundled catalog is synthetic prototype data only; it is not client-ready
content. Phases 5 to 8 add deterministic catalog resolution, structured intake
clarification, schema-constrained LLM brief extraction, and a bounded pipeline
that stops for clarification or returns eligible source-backed catalog records.
Phase 9 adds LLM menu selection restricted to those eligible IDs and attaches
the exact selected-menu, venue, and regional-configuration source citations.
Phase 10 adds deterministic, source-backed baseline pricing: an explicitly
mapped menu price is multiplied by the extracted guest count and declared venue
fees are added. Missing mappings, unsupported price units, and invalid source
data stop for clarification rather than produce a guessed figure. It does not
yet provide semantic document-chunk retrieval or complete regional pricing
rules such as tax, service charge, staffing, and rounding.
Phase 11 turns a valid priced result into a reproducible proposal record with
its exact total and source references. Phase 12 adds a fail-closed rendering
service: it fills only the selected venue's approved DOCX template and converts
the result to PDF through Gotenberg. It is not wired to a portal or job route
yet, and real client templates are not included in this repository.
Phase 13 connects the bounded pipeline, proposal persistence, and rendering in
one internal backend workflow. It stores a source-backed `PRICED` proposal
before rendering and records `RENDERED` only when its matching DOCX/PDF paths
are safely available. It remains unavailable from a route, worker, or UI until
a later reviewed workflow adds those boundaries.
Phase 14 adds the localhost internal portal's fail-closed Microsoft Entra
authentication foundation: signed sessions, a CSRF-protected logout, and a
reviewer allowlist for later approval actions. It does not add a proposal
route, portal screen, reviewer approval, or remote access.
Phase 15 adds the first authenticated internal review portal at `/portal`.
An internal user selects an active approved regional context, submits an event
brief to the existing constrained draft workflow, receives clarification when
the workflow cannot safely continue, and reviews stored rendered drafts with
line-item provenance and DOCX/PDF downloads. It has no price edits, approval,
override, export, customer-enquiry, or remote-access action. The prototype
template mount contains only the sanitized sample templates; configuring real
client templates remains an approved-source onboarding task.
Phase 16 adds the protected internal review lifecycle: staff can start review
or request changes with an audit reason, and only an allowlisted reviewer can
approve a complete rendered, source-backed proposal. Approval remains an
internal state only: it does not export, share, or send an artifact. A change
request does not alter a rendered price, quantity, inclusion, or total; it
requires a new source-backed draft because approved regional re-pricing and
re-rendering rules are not yet implemented.
Phase 17 adds an optional local Ollama runtime for cost-free local-model
testing. It uses the same constrained schema extraction and eligible-menu
selection boundaries as hosted providers, has no published Ollama port, and
does not read an API key when `LLM_PROVIDER=ollama`. The initial local test
model is `llama3.2:3b`; it must be downloaded explicitly and evaluated before
any real-client use.
A live extraction call requires an administrator-configured provider and pinned
model ID; tests never call an LLM. The product does not yet contain customer
enquiry routes, applied reviewer overrides, proposal export, or installer
automation.

The product will be delivered as a dedicated, isolated deployment for each
client. The future customer intake channel is called the **Catering Enquiry
Assistant**; it will be separate from the internal proposal portal and cannot
quote, confirm availability, or issue a proposal.

## Development

Install the project dependencies with Python 3.12:

```powershell
uv sync
```

Copy `.env.example` to `.env` if local setting overrides are needed. Do not
store secrets in `.env.example` or commit `.env`.

Run the checks:

```powershell
uv run ruff check .
uv run ruff format --check .
uv run mypy src
uv run pytest
uv run python -m evals.run --suite golden --mode structured
```

`tests/integration` starts a disposable PostgreSQL + pgvector container (the
same pinned image as Compose) and is skipped when Docker Desktop is not
running. It never touches the Compose stack or its volumes.

Run the development server:

```powershell
uv run uvicorn catering_agent.api.main:app --reload --host 127.0.0.1 --port 8080
```

`GET /healthz` reports application-process liveness. `GET /readyz` reports
readiness only when PostgreSQL, the Alembic head, pgvector, Gotenberg, required
file secrets, and an active catalog version are present.

## Local container runtime

Docker Desktop with the WSL2 backend is required. The stack is strictly local:
only the internal portal is published at `http://127.0.0.1:8080`; PostgreSQL
and Gotenberg have no host ports.

1. Copy `docker/.env.template` to the ignored `docker/.env` file.
2. Create the ignored `docker/secrets/db_password`,
   `docker/secrets/llm_api_key`, `docker/secrets/entra_client_secret`, and
   `docker/secrets/auth_session_secret` files. Configure the non-secret Entra
   tenant/client IDs and reviewer allowlist in `docker/.env`. See the
   administrator guide before starting the authenticated portal. Do not commit
   secret files or put their values in `.env`.
3. Start the runtime from the repository root:

   ```powershell
   docker compose --env-file docker/.env -f docker/docker-compose.yml up -d --build
   ```

   To test the local Llama provider instead, set `LLM_PROVIDER=ollama` and
   `LLM_MODEL=llama3.2:3b` in `docker/.env`, then start the optional service
   using `--profile local-llm`. Follow the administrator guide to download the
   model into its persistent local Docker volume.

The `migrate` service must complete successfully before the app and worker can
start. Activate the bundled synthetic test catalog only for local verification:

```powershell
docker compose --env-file docker/.env -f docker/docker-compose.yml run --rm worker python -m catering_agent.knowledge.ingest --source local --path /app/data/samples
```

After a valid catalog is activated, `/readyz` returns HTTP 200. Never use the
bundled sample as business data; real client source files must be approved,
declared, and ingested through their supported adapter.

When Entra is configured, open `http://localhost:8080/auth/login`. A successful
sign-in redirects to the internal review portal at
`http://localhost:8080/portal`.
