# EIAOP: Enterprise Intelligence & Agent Orchestration Platform

A multi-tenant platform for building, running, governing, evaluating and observing AI agents that work with enterprise
documents, databases, APIs and MCP servers.

- Agents as immutable, versioned configurations, published per environment with an optional quality gate
- Durable multi-agent workflows (supervisor, planner, parallel, conditions, human approval) on LangGraph behind a port
- Hybrid retrieval with citations that are checked, not just printed
- Natural language to validated, read-only SQL, with every finding typed by how it was obtained
- MCP client and a real MCP test server; one permission, approval and audit path for every tool
- Model gateway over Ollama, OpenAI-compatible, Claude, Gemini, Hugging Face and Transformers
- Golden datasets, paired regression tests with intervals, calibrated judge, live-traffic scoring
- Traces, Prometheus metrics, Grafana dashboard, hash-chained audit log

## Run it

Needs Docker Desktop and, for real answers, [Ollama](https://ollama.com) with two models:

```bash
ollama pull llama3.2:3b
```
```bash
ollama pull nomic-embed-text
```
```bash
./scripts/bootstrap.sh
```
```bash
docker compose up -d --build --wait
```

Open http://localhost:8411 and sign in as `admin@halden.example.com` with the `SEED_ADMIN_PASSWORD` from `.env`.
Other seeded accounts, same password: `engineer@`, `analyst@`, `viewer@halden.example.com`, and a second tenant `admin@cobalt.example.com`.
API reference: http://localhost:8410/docs

Prometheus, Grafana and an OpenTelemetry collector: `docker compose --profile observability up -d`, then http://localhost:3491.

No model server? The platform still starts. Agents report the failure, and retrieval falls back to keyword search and says so.
To explore without a model, choose **Test engine** in the playground; it is rule-based and labelled as such everywhere.

## Develop

```bash
docker compose up -d postgres redis
```
```bash
cd backend && uv venv --python 3.12 && uv pip install -r requirements-dev.txt && .venv/bin/alembic upgrade head
```
Then, in separate terminals from `backend/`: `.venv/bin/python -m mcp_servers.projects_server`, `.venv/bin/python -m app.database.seed` (once),
`.venv/bin/uvicorn app.main:app --reload --port 8410`, `.venv/bin/python -m app.workers.main`. In `frontend/`: `npm ci && npm run dev` (port 5410).

## Test

| Suite | Command |
|---|---|
| Unit, integration, security | `cd backend && .venv/bin/pytest` (needs postgres and redis running) |
| End to end, in a browser, against Docker | `cd frontend && npm run e2e` (`LIVE=1` adds the real-model test) |
| Load | `RATE_LIMIT_PER_MINUTE=1000000 docker compose up -d api` then `backend/.venv/bin/python scripts/load_test.py` |
| The five scenarios on a real model | `backend/.venv/bin/python scripts/run_scenarios.py` |

## Connect a hosted model

Add a key in **Model gateway**, or set `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, `OPENAI_API_KEY` (with `OPENAI_BASE_URL`) or `HUGGINGFACE_API_KEY`
in `.env`. Press **Check** to list the provider's models and register the ones you want. Enter prices from your contract: until then cost is
shown as unpriced, never as zero.

## Documents

| | |
|---|---|
| [Architecture](docs/01-architecture.md) | Principles, diagrams, boundaries, risks, decision records |
| [Data model](docs/02-data-model.md) · [API contracts](docs/03-api-contracts.md) · [Roadmap](docs/04-roadmap.md) | |
| [Operations](docs/05-operations.md) | Production configuration, backup, scaling, runbook |
| [Scenarios](docs/06-scenarios.md) | The five demonstrations and what each should show |
| [Status report](docs/07-status.md) | Acceptance criteria, measured results, known gaps |
| [Extending](docs/08-extending.md) | Plugins, SDK, adapters |
| [Coding standards](docs/coding-standards.md) | |
