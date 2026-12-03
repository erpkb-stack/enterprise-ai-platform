# EIAOP — Architecture

Enterprise Intelligence & Agent Orchestration Platform. Written before implementation; kept in step with the code.

## 1. Principles

1. **The domain owns the design.** Agents, tools, memory, retrieval and evaluation are plain Python. LangGraph is one
   adapter behind `WorkflowEngine` (`orchestration/engine.py`); no domain module imports it. LangChain is not used.
2. **Deterministic first, model second.** Arithmetic, statistics, SQL validation, permissions, citation checks and
   regression verdicts are computed. Models plan, phrase and interpret. A model never grades itself unaided.
3. **Everything a model or tool emits is untrusted input.** Permission checks happen outside the model, in code.
4. **Tenant isolation is enforced twice**: PostgreSQL row-level security, and organization filters in services.
5. **No invented numbers.** Every figure in the UI is an aggregate of stored rows; missing is shown as missing.
6. **Earn each dependency.** PostgreSQL carries relational data, vectors, keyword search, job queue and checkpoints.
   Kafka is deliberately absent (ADR-003).

## 2. System context

```mermaid
flowchart LR
  eng[Engineers] & ana[Analysts] & biz[Business users] --> P((EIAOP))
  ext[Other services / SDK] --> P
  P --> LLM[Model providers<br/>Ollama · OpenAI-compatible · Claude · Gemini · Hugging Face]
  P --> MCP[MCP servers]
  P --> DS[(Enterprise databases<br/>PostgreSQL · MySQL · SQLite)]
  P --> API[REST / GraphQL services]
  IdP[OIDC identity provider] --> P
  P --> OBS[OTLP collector · Prometheus · Grafana]
```

## 3. Containers

```mermaid
flowchart TB
  subgraph L1[1 · Experience]
    UI[React SPA<br/>17 screens]
    SDK[Python SDK]
  end
  subgraph L2[2 · API & Identity]
    API[FastAPI /api/v1<br/>JWT · API keys · OIDC · RBAC · rate limits]
  end
  subgraph L3[3 · Agent Platform]
    RT[Agent runtime] --- OR[Workflow engine<br/>LangGraph adapter]
    TR[Task router] --- TL[Tool executor + MCP client]
    MEM[Memory]
  end
  subgraph L4[4 · Intelligence]
    GW[Model gateway] --- RAG[Retrieval pipeline]
    SQL[NL→SQL + analytics] --- EV[Evaluation]
  end
  subgraph L5[5 · Data]
    PG[(PostgreSQL 16<br/>RLS · pgvector · FTS · queue · checkpoints)]
    RD[(Redis<br/>rate limits · pub/sub · cache)]
    OBJ[(Object store<br/>encrypted FS or S3)]
  end
  subgraph L6[6 · Operations]
    TRC[OpenTelemetry + span store] --- MET[Prometheus metrics] --- AUD[Hash-chained audit log]
  end
  WK[Worker process] --> L3
  UI & SDK --> API --> L3 --> L4 --> L5
  L3 & L4 -.-> L6
```

The API and worker run the same image. The worker claims jobs from PostgreSQL (`FOR UPDATE SKIP LOCKED`), so
ingestion, workflows, evaluations, resumed approvals and webhooks survive a restart of either process.

## 4. Component boundaries

| Package | Owns | May depend on | Must not know about |
|---|---|---|---|
| `core` | config, errors, envelopes, crypto, events | – | any domain |
| `security` | identity, RBAC, PII, injection scan, audit, rate limits | core, database | agents |
| `models` | provider adapters, gateway (retry, breaker, fallback, cost) | core, database, observability | agents, HTTP |
| `routing` | model policy, task router | models, tools (read) | LangGraph |
| `tools` / `mcp` | registry, permission gate, execution, normalisation | security, core | models |
| `retrieval` | parse → chunk → embed → search → rerank → compress → cite | models (embeddings) | agents |
| `memory` | six memory types, scoping, versions | retrieval embeddings | agents |
| `analytics` | SQL guard, adapters, NL→SQL, statistics, typed insights | models | agents |
| `agents` | registry, versions, runtime loop | all of the above | LangGraph |
| `orchestration` | definitions, node handlers, engine port + LangGraph adapter | agents, tools | HTTP |
| `evaluations` | metrics, judge, calibration, runs, comparisons | agents, retrieval | HTTP |
| `observability` | spans, metrics, aggregates | database | domains |
| `api` | HTTP mapping only | services | SQL details |

Extension without touching core: modules named in `EIAOP_PLUGINS` get a `PlatformRegistry` and can register tools,
model providers, rerankers, tool adapters and evaluation metrics.

## 5. Agent execution lifecycle

```mermaid
sequenceDiagram
  participant U as User
  participant R as Runtime
  participant T as Task router
  participant K as Retrieval / Memory
  participant G as Gateway
  participant X as Tool executor
  U->>R: input + Idempotency-Key
  R->>R: permission · injection scan · limits
  R->>T: which tools / retrieval / approval / model?
  T-->>R: decision with reasons (stored on the execution)
  R->>K: recall + retrieve (tenant scoped)
  R->>G: messages + only the routed tools
  G->>G: breaker → rate limit → retry → fallback
  G-->>R: tool calls or text
  R->>X: permission → schema → approval → timeout → run
  X-->>R: normalised result, wrapped as untrusted data
  R->>R: verify citations · redact PII
  R-->>U: answer, sources, trace, cost
```

## 6. Orchestration

A workflow is data (nodes + edges). Node types: `agent`, `supervisor`, `planner`, `tool`, `retrieval`, `sql`, `condition`,
`approval`, `transform`, `aggregate`, `input`, `output`. The LangGraph adapter compiles it to a `StateGraph` with a
PostgreSQL checkpointer: fan-out runs in parallel, `approval` uses a durable interrupt, and restart resumes from the last
completed step. Each node has timeout, retries with backoff, and `on_error: fail|continue`. Cancellation is checked between steps.

## 7. Security model

- **Identity**: Argon2 passwords, 15-minute access JWT, rotating refresh tokens, API keys (SHA-256 at rest), OIDC code + PKCE.
- **Authorization**: permission codes on roles; agents additionally carry an allow-list. Effective rights are the *intersection*
  of caller and agent — an agent cannot lend a caller rights they lack.
- **Two-step sign-in**: TOTP (RFC 6238) with replay protection, lockout that spans challenges, single-use recovery codes, and an organization policy.
  A session carries how it was proven (`password`, `mfa`, `sso`); tightening the policy ends weaker sessions at their next refresh.
- **Links** (invitation, reset): single use, hashed at rest, carried in URL fragments so they never reach a server log. Emails are encrypted in the
  outbox and erased once sent. Issuing one for someone requires holding every permission they hold.
- **Documents**: a base or a document can be limited to people, teams and roles. The rule is stated twice, in the query and as a restrictive RLS policy
  keyed on `app.user_id`; either alone is sufficient. `knowledge.admin` manages access without reading; self-grants are audited.
- **Derived content**: a run that touches a restricted document flags itself, its parents, its conversation and its trace (`security/restricted.py`).
  Flagged output, traces, tool results and evaluation answers are shown only to the person the run was for, and cannot become shared memory.
- **Spend**: each model call reserves its worst case under a lock on the budget, then settles what it used in the transaction that records the call.
- **Isolation**: the API connects as `eiaop_app` (no BYPASSRLS); each transaction sets `app.org_id`; policies cover every tenant table.
- **Tools**: permission → JSON schema → risk/approval → timeout → size cap → injection scan → audit.
- **SQL**: AST allow-list, single SELECT, sensitive-column lineage, cost ceiling, row cap, timeout, read-only role, read-only transaction.
- **Egress**: outbound fetches resolve DNS and refuse private, loopback and link-local ranges unless allow-listed.
- **At rest**: Fernet for secrets and stored originals; volume encryption is a deployment duty. **In transit**: TLS at ingress.
- **Logs**: structured JSON with secret scrubbing; prompts are not logged. Trace payloads are PII-redacted previews.

## 8. Risks and mitigations

| Risk | Mitigation |
|---|---|
| Local CPU model is slow and weak | Short prompts, deterministic stats, semantic layer + verified queries for SQL, async jobs, streamed progress |
| Prompt injection through documents or tools | Delimited untrusted blocks, scanner, code-side permissions, approvals for side effects |
| Model-written SQL leaks or harms | Seven independent controls, see `analytics/sql_guard.py` |
| RLS bypass through pooled connections | `SET LOCAL` per transaction; tests assert isolation using raw SQL |
| Framework lock-in | Engine port, provider interface, no LangChain types in domain |
| Judge bias | Deterministic metrics decide; judge advisory until calibrated vs human labels |
| Small benchmark noise called a regression | Paired bootstrap interval; verdict "inconclusive" is allowed |
| Unpriced models show $0 | Cost is `null` and labelled "unpriced" until an admin enters rates |

## 9. Decision records

- **ADR-001 PostgreSQL + pgvector before a vector database.** One transaction covers chunk, text index, vector and RLS. Revisit past ~5M chunks.
- **ADR-002 LangGraph behind a port.** Gives durable checkpoints, interrupts and parallel supersteps; replaceable.
- **ADR-003 No Kafka yet.** Queue + outbox in PostgreSQL meets current throughput; `EventBus` is the seam for a Kafka adapter.
- **ADR-004 httpx adapters rather than vendor SDKs.** Five small adapters, one error taxonomy, no transitive SDK churn.
- **ADR-005 A deterministic engine exists for tests.** It is named *Test engine (rule-based, not an LLM)*, is never a silent fallback, and every result it produces is marked.
- **ADR-006 Two database roles.** `eiaop` owns/migrates and serves cross-tenant system paths (sign-in, job claim); `eiaop_app` serves requests under RLS.
