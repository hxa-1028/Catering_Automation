# Administrator guide

## Local runtime and internal authentication (Phase 14)

This proof of concept runs only on the installing machine. Do not expose the
internal portal to a LAN or the internet.

Before starting it, install Docker Desktop with the WSL2 backend. From the
repository root, copy `docker/.env.template` to `docker/.env`, then create
these ignored secret files. Restrict them to the installing user and never add
their values to Git or `docker/.env`.

1. `docker/secrets/db_password` — the generated PostgreSQL password.
2. `docker/secrets/llm_api_key` — the configured provider key, used only when
   the LLM extraction step runs when Anthropic or OpenAI is selected. Ollama
   does not read its contents, but the shared Compose configuration still
   expects the existing file.
3. `docker/secrets/entra_client_secret` — the Microsoft Entra web-app client
   secret supplied by the client's Entra administrator.
4. `docker/secrets/auth_session_secret` — a locally generated random secret
   that signs browser sessions. It must contain at least 32 characters.

Set the non-secret identity configuration in `docker/.env`:

```text
ENTRA_TENANT_ID=<client Entra tenant GUID>
ENTRA_CLIENT_ID=<web app registration GUID>
REVIEWER_ALLOWLIST=reviewer1@client.example,reviewer2@client.example
```

Register `http://localhost:8080/auth/callback` as the web application redirect
URI in Microsoft Entra (replace `8080` if `APP_PORT` differs). Configure the
application for the client organization and delegated `User.Read` permission.
The administrator must provide the tenant ID, client ID, client secret, and
approved reviewer UPNs; do not substitute example values.

Generate the session-signing secret from the repository root:

```powershell
$bytes = New-Object byte[] 32
$rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
try {
    $rng.GetBytes($bytes)
    [IO.File]::WriteAllText(
        "$PWD\docker\secrets\auth_session_secret",
        [Convert]::ToBase64String($bytes),
        [Text.UTF8Encoding]::new($false)
    )
}
finally {
    $rng.Dispose()
}
```

In `docker/.env`, set `LLM_PROVIDER` to `anthropic`, `openai`, or `ollama`,
and set `LLM_MODEL` to the approved pinned model ID. Keep a hosted-provider
API key only in `docker/secrets/llm_api_key`. Confirm the client's approved
data-handling arrangement before enabling a hosted provider, because submitted
event text and contact information are sent to that provider.

### Local Ollama test setup

For local CPU-only Llama testing, set the following in `docker/.env`:

```text
LLM_PROVIDER=ollama
LLM_MODEL=llama3.2:3b
```

Start the optional internal Ollama service with the rest of the runtime. Its
port is intentionally not published to Windows or a network:

```powershell
docker compose --profile local-llm --env-file docker/.env -f docker/docker-compose.yml up -d --build
```

After the `ollama` container is running, download the model once into its
persistent Docker volume:

```powershell
docker compose --profile local-llm --env-file docker/.env -f docker/docker-compose.yml exec ollama ollama pull llama3.2:3b
```

The first download requires internet access and uses several GB of Docker disk
space. The model runs on the local machine; it has no API key and does not send
the event brief to OpenAI or Anthropic. Run the portal draft test only after
the download succeeds. On a CPU-only laptop, the first schema-constrained
extraction can take up to three minutes. Do not expose Ollama port 11434.

Start the services with:

```powershell
docker compose --env-file docker/.env -f docker/docker-compose.yml up -d --build
```

The app is available only at `http://127.0.0.1:8080`. `GET /healthz` confirms
that its process is running. `GET /readyz` confirms the database, migration
head, pgvector extension, document converter, required secrets, configured
identity values, and active catalog version. The app fails closed when identity
configuration is missing. Start the Entra sign-in flow at
`http://localhost:8080/auth/login` (replace `8080` if `APP_PORT` differs),
because this exact localhost origin is registered with Entra. This phase
establishes authentication only; it does not provide proposal screens or
approval actions.

## Local prototype catalog ingestion

The repository includes a fictitious, sanitized catalog solely to verify the
local ingestion path. It is not approved client content and must never be used
to create a client proposal.

After the services are running, validate and activate that prototype catalog:

```powershell
docker compose --env-file docker/.env -f docker/docker-compose.yml run --rm worker python -m catering_agent.knowledge.ingest --source local --path /app/data/samples
```

The command validates every record, records the file hash and source location,
and activates the entire version in one database transaction. If validation
fails, it leaves the active catalog unchanged. Confirm readiness afterward at
`http://127.0.0.1:8080/readyz`.

Do not publish database or document-converter ports, move secret values into
environment files, or treat this local prototype as remote production hosting.
