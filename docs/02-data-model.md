# Data model

All tenant tables carry `organization_id`, are indexed on it, and are covered by a `tenant_isolation` RLS policy. Source of truth:
`backend/app/database/models.py` and `backend/migrations/`.

```mermaid
erDiagram
  organizations ||--o{ users : has
  organizations ||--o{ teams : has
  organizations ||--o{ roles : has
  roles }o--o{ permissions : grants
  users }o--o{ roles : holds
  teams }o--o{ users : groups
  agents ||--o{ agent_versions : "immutable versions"
  agents ||--o{ agent_deployments : "env -> version"
  agent_versions ||--o{ agent_executions : runs
  agent_executions ||--o{ tool_executions : calls
  agent_executions ||--o{ model_requests : calls
  workflow_definitions ||--o{ workflow_nodes : contains
  workflow_definitions ||--o{ workflow_edges : contains
  workflow_definitions ||--o{ workflow_executions : runs
  workflow_executions ||--o{ approvals : pauses
  model_providers ||--o{ models : offers
  mcp_servers ||--o{ tools : exposes
  knowledge_bases ||--o{ documents : holds
  documents ||--o{ document_chunks : splits
  document_chunks ||--|| embeddings : vector
  evaluation_datasets ||--o{ evaluation_cases : golden
  evaluation_datasets ||--o{ evaluation_runs : measured
  evaluation_runs ||--o{ evaluation_results : per-case
  data_sources ||--o{ sql_queries : history
```

Supporting tables: `memory_records`, `conversations`, `messages`, `audit_events` (hash chain), `usage_metrics` (daily rollup),
`trace_spans`, `jobs`, `webhooks`, `webhook_deliveries`, `api_keys`, `refresh_tokens`, `secrets`, `insights`, `human_feedback`.

Governance tables (migration 0003): `budgets`, `budget_usage` (per period), `budget_reservations` (in flight), `user_mfa`, `mfa_recovery_codes`,
`auth_tokens` (hashed invitations, resets and challenges), `email_messages` (outbox), `access_grants`, `restricted_traces`.

Notable indexes: HNSW cosine on `embeddings.vector` and `memory_records.vector`; GIN on `document_chunks.tsv`; partial index on runnable
`jobs`; unique `(organization_id, slug)` on agents; unique `(organization_id, idempotency_key)` on executions.
