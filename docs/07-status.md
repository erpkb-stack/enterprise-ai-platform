# Status report

Verified 30 November 2026 on an Intel Mac (12 threads, 16 GB, no GPU, heavily loaded), Docker Compose from empty volumes, real model `llama3.2:3b`
and `nomic-embed-text` through Ollama.

## Acceptance criteria

| # | Criterion | Evidence |
|---|---|---|
| 1 | Register and authenticate | e2e 1-2; refresh rotation, lockout, forged-token tests |
| 2 | Create and configure agents | e2e 3; version, clone, archive, publish tests |
| 3 | Real LLM requests | scenarios 1-5 on llama3.2:3b |
| 4 | Discover and run authorized tools | tool routing evaluation 3 of 3 on the real model; permission and allow-list tests |
| 5 | MCP against a real server | official SDK server over Streamable HTTP with bearer auth; scenario 4 |
| 6 | Ingest and retrieve documents | PDF, DOCX, XLSX, CSV, JSON, HTML, MD, TXT seeded; e2e 4 |
| 7 | RAG with sources | scenario 1; citations checked per claim |
| 8 | Memory with isolation | per-user, per-tenant and permission-gated tests |
| 9 | Questions become validated SQL | 5 of 5 execution accuracy (see caveat) |
| 10 | SQL returns real rows | e2e 5-6; scenario 2 |
| 11 | Multi-step workflows | parallel, join, condition, retry, checkpoint resume, approvals; scenario 3 |
| 12 | Measurable evaluation | scenario 5; retrieval benchmark |
| 13 | Traces | every run; parent links asserted in tests |
| 14 | Dashboards show telemetry | numbers asserted equal to rows; Prometheus scraped both targets, alerts loaded; OTLP export received |
| 15 | Usage and cost | per model, agent, day; unpriced stays unpriced |
| 16 | Compose starts everything | from empty volumes in about 66 s after build |
| 17 | Tests pass | see below |
| 18 | Documentation | README and this folder |

## Tests

| Suite | Result |
|---|---|
| Unit, integration, security (pytest, real PostgreSQL, Redis and MCP) | 175 passed |
| Browser end to end against Docker, including one real-model test | 11 passed |
| Coverage | 77% of lines reported; async HTTP handlers are under-counted on Python 3.13 |

## Five scenarios, real model

| Scenario | Time | Result |
|---|---|---|
| 1 Research | 42 s | Atlas decisions summarized, cited per statement |
| 2 Analytics | 97-143 s | Found the planted 25.8% fall in Q2 2026 and the 41.3% rebound; labelled indicative |
| 3 Investigation | 251 s | Named migration 0187 and the index-to-sequential-scan change; three specialists with evidence |
| 4 MCP | 14-18 s | Correct status, owner, blocker; write tool withheld because the request asked for no change |
| 5 Quality | 6 min | Regression detected on citation correctness (0.93 to 0.43, interval excludes zero), verdict quoted verbatim |

Also exercised live: human review then separate-approver publish; high-risk self-approval refused (403); worker killed mid-run, job resumed and completed in 112 s.

## Measured quality

Retrieval benchmark (16 questions): recall@5 1.00, MRR 1.00, nDCG 1.00, precision 0.40 (most questions have one relevant document). Small corpus: this shows the pipeline works, not that
retrieval is solved. Tool routing 3 of 3. NL to SQL 5 of 5.

## Load, single API and worker process, test engine instead of a model

| Test | Throughput | p50 / p95 / p99 |
|---|---|---|
| API read, 40 concurrent | 48/s | 789 / 1075 / 1561 ms |
| Hybrid retrieval over 960 passages, 20 concurrent | 21/s | 936 / 1340 / 1458 ms |
| Model gateway, 30 concurrent | 45/s | 636 / 859 / 1029 ms |
| Agent run with a tool, 25 concurrent | 7.4/s | 3.1 / 3.8 / 4.3 s |
| Queue drain | 8.0 runs/s | no failures |

## Found and fixed while testing
Whole-row and alias-renaming bypasses in the SQL guard · an over-strict guard that refused `ORDER BY` aliases · a metric tool reporting the wrong earlier query plan · a specialist counted as successful
without using its tools · a tool call printed as text · a model softening a computed verdict · write tools offered for read requests · platform work failing instead of waiting on a provider limit ·
security headers dropped by nginx location blocks.

## Known gaps and honest limits

1. **Hosted models are implemented but not exercised live.** Claude, Gemini, OpenAI-compatible and Hugging Face adapters are tested against wire formats only; no keys were available.
2. **The local model is small and slow.** Answers vary between runs. Scenario 3's synthesis cites the right finding about half the time (grounding 0.5); the score is shown to the user.
3. **The NL-to-SQL set has five cases, and two checks (breakdown shape, governed filters) were added after it exposed failures.** Expand it before relying on the number.
4. **OIDC, S3, MySQL, the Transformers provider and the cross-encoder reranker are implemented but not verified** against a live service. Cross-encoder and Transformers need `requirements-ml.txt`.
5. **Kubernetes manifests render and validate but were not applied** to a cluster. The web image must be rebuilt on an unprivileged nginx for restricted pods.
6. **Judge calibration** is implemented and refuses to run below ten human ratings; none exist yet.
7. **A specialist that asks for approval inside a supervisor** is reported as missing from that report rather than resuming it. Agent and tool nodes do resume.
8. **Circuit breakers are per process.** Share them through Redis before running many replicas.
9. **MCP stdio servers are refused on purpose** (tenant-supplied command lines). MCP OAuth is not implemented; bearer tokens are.
10. **Restricted columns are enforced in the SQL policy**, not by a separate database role.
11. Kafka is deliberately absent (ADR-003).
