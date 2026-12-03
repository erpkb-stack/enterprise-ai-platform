# API contracts

Base path `/api/v1`. Interactive reference: `/docs` · schema: `/openapi.json`.

**Success** `{"data": …, "meta": {"request_id": "…", "page": 1, "page_size": 25, "total": 0}}`
**Failure** `{"error": {"code": "permission_denied", "message": "…", "details": {}}, "meta": {"request_id": "…"}}`

Codes: `validation_error` 422 · `unauthenticated` 401 · `permission_denied` 403 · `not_found` 404 · `conflict` 409 ·
`rate_limited` 429 · `policy_violation` 400 · `provider_unconfigured` 424 · `provider_error` 502 · `timeout` 504 · `internal_error` 500.

Auth: `Authorization: Bearer <jwt>` or `X-API-Key`. `Idempotency-Key` honoured on executions. `X-Request-ID` echoed.

| Area | Endpoints |
|---|---|
| Auth | `POST auth/register · login · refresh · logout`, `GET auth/me`, `GET auth/oidc/login · callback`, `auth/api-keys` |
| Sign-in security | `auth/mfa` + `begin · confirm · disable · recovery-codes · verify · enroll/begin · enroll/confirm`, `auth/password/forgot · reset`, `auth/invitations/inspect · accept` |
| Users | `users` + `reset-password · reset-mfa`, `invitations`, `roles`, `teams`, `permissions` |
| Budgets | CRUD `budgets`, `budgets/{id}/history`. A refused call returns 402 `budget_exceeded` |
| Agents | CRUD `agents`, `versions`, `clone`, `archive`, `publish`, `execute`, `execute/stream` (SSE), `executions` |
| Workflows | CRUD `workflows`, `validate`, `execute`, `workflow-executions/{id}` + `cancel · resume · events` (SSE), `approvals/{id}/decide` |
| Tools / MCP | `tools`, `tools/{id}/execute`, `mcp-servers` + `connect · discover · test` |
| Models | `models`, `providers`, `models/route`, `models/chat`, `models/requests` |
| Knowledge | `knowledge-bases`, `documents` (upload / web), `retrieval/search · answer · evaluate` |
| Access | `knowledge-bases/{id}/access`, `documents/{id}/access`, `access/subjects`; uploads take `visibility=restricted` |
| Memory | `memory` CRUD, `memory/search` |
| Analytics | `data-sources`, `analytics/ask · validate · execute · history`, `analytics/insights` |
| Evaluation | `evaluation/datasets · cases · runs · compare · feedback · calibrate` |
| Observability | `observability/summary · health · traces · traces/{id} · timeseries`, `usage`, `audit` |
| Platform | `jobs/{id}`, `webhooks`, `settings`, `WS /ws/events`, `/health/live · ready`, `/metrics` |
