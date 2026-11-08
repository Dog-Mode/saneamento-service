# Saneamento service

## Owner
Service owner to be confirmed; Matheus owns gateway/deployment integration (#78 in DogMode).

## Responsibility
Generate reviewable cleansing proposals and audited outputs without changing source datasets.
Domain implementation and conventions are documented in CLAUDE.md; read it before editing.

## Stack
Python 3.11, uv, FastAPI, MCP, pandas and scikit-learn; uv.lock pins dependencies.

## Commands
- `uv run pytest` runs credential-free tests; real-provider/data tests remain opt-in.
- `uv run ruff check src tests` checks service conventions.
- `docker build -t dogmode-saneamento .` builds the non-root runtime.
- `uv run saneamento api` starts the HTTP service.

## Conventions
Preserve Portuguese domain names and existing Ruff conventions. No source workbook is overwritten.
Every non-health route requires internal authentication before processing data.

## Contracts
The gateway forwards authenticated User requests under `/saneamento/api/*` to `/api/*` here.
It supplies X-Internal-Token, X-User-Id and X-User-Role=cadastrista. Health is GET /health.
Shared analyst workspace; no cross-company tenancy model is implemented. Payloads remain documented
in README.md; frontend parser and allowlist must track API changes.

## Data
Local or S3 source files, immutable result directories and session audit files. Compose persists
/app/runs in saneamento-data. Real AWS integration and concurrent S3 publication remain pending.
