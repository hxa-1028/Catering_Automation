# ADR 0002: Ollama Is a Development-Only LLM Provider

**Status:** Accepted

**Date:** 2026-12-22

## Context

Phase 17 added an Ollama provider so developers can exercise brief extraction
and menu selection on a local model, with no API cost and no API key. AGENTS.md
§1-C and §2 name Anthropic Claude (default) and OpenAI as the supported
providers. A small local model (for example `llama3.2:3b` on a CPU) extracts
less reliably than the pinned hosted models, and no extraction baseline has
been recorded for it.

## Decision

- Ollama is a **development and testing provider only**. It is not offered by
  the installer wizard (§9.1) and is not a supported provider for a client
  deployment.
- Ollama is used only with synthetic or sanitized data, never with real client
  briefs.
- It runs behind the same provider interface and the same safety boundaries as
  the hosted providers: schema-validated output, evidence-span checks,
  candidate-ID validation for menu selection, and metadata-only call logging.
- Its port (11434) is never published to the host or a network. It runs only
  under the `local-llm` Compose profile.

## Consequences

- Passing tests or golden cases with Ollama is not evidence for a production
  model. A model change for a client deployment still needs the live golden
  and extraction evals (AGENTS.md §18) on Anthropic or OpenAI.
- Promoting Ollama, or any self-hosted model, to a supported production
  provider needs a new ADR. That ADR must record a baseline extraction eval,
  hardware sizing, and the data-handling review that AGENTS.md §17 lists as a
  future option.
