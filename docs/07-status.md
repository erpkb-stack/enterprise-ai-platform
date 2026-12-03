# Status report

Verified 30 November and 1 December 2026 on an Intel Mac (12 threads, 16 GB, no GPU, heavily loaded), Docker Compose from empty volumes, real model `llama3.2:3b`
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
| 9 | Questions become validated SQL | 11 of 20 on held-out questions (6 before the fixes); 29 of 40 on the tuning set (see below) |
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
| Unit, integration, security (pytest, real PostgreSQL, Redis, MCP and SMTP conversation) | 212 passed |
| Browser end to end against Docker, including one real-model test | 14 passed |
| Coverage | 78% of lines reported; async HTTP handlers are under-counted on Python 3.13 |

## Budgets, sign-in security and document permissions (1 December)

| Feature | Evidence |
|---|---|
| A limit holds under concurrency | 40 simultaneous calls against a limit: spend never passed it, and equals the sum of the calls allowed |
| No deadlock | 5 overlapping budgets, 50 concurrent operations |
| Cancelled and unreported calls | charged an estimate, flagged `estimated`; nothing left reserved |
| Two-step sign-in | RFC 6238 vectors; replay, guessing, leftover challenge and session-downgrade attempts refused |
| Invitations and resets | end to end through a live SMTP conversation; link absent from database, jobs and listings |
| Document permissions | search, listing, direct read, tools, agents, workflows, conversations, traces, evaluation, live streams; each layer tested with the other off |
| Real model | the owner got the cited answer; a colleague got "no information"; colleague and administrator saw nothing of the run |
| Tests have teeth | 20 safeguards removed one at a time; every removal is caught (one was not at first, so a test was added) |

Budget overhead on the gateway, test engine, 30 concurrent, loaded machine: about 10% for one budget, within noise for two and three.
The existing database was upgraded in place, and migration 0003 was rolled back and reapplied on the test database.

Limits of this work:

- **Email is verified over real SMTP to a local mailbox**, not through a commercial provider; STARTTLS and login are untested.
- **Single sign-on accounts follow the identity provider's two-step rules**; local two-step is not applied to them.
- **Policy "everyone" lets a person enrol at next sign-in**, so someone holding a stolen password could enrol first. Enrol before enforcing.
- **Access tokens already issued last up to 15 minutes** after a policy change. Deactivation, reset and sign-out are immediate.
- **Whoever can approve an action sees its arguments**, even from a restricted run; they cannot decide otherwise.
- **Losing access does not erase answers already given** to the person who asked. Paused runs are re-checked before they resume.
- **Restricted text is sent to whichever model the agent uses**, and to MCP tools it calls, like any other text.
- **Uploading the exact bytes of a hidden document** into the same base reports a duplicate.
- **A person in several teams counts toward every one of those team budgets.** A sub-agent's spend counts toward its own budget, not its supervisor's.
- **No connector maps permissions from another system yet.** Access is set here.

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
retrieval is solved. Tool routing 3 of 3.

NL to SQL, 2 December, `llama3.2:3b`, 40 questions (`datasets/nl2sql.json`): **26 of 40 (65%)**, 38 of 40 produced valid SQL, median 31 s per question.

| Group | Correct |
|---|---|
| Simple lookups and filters | 8 of 9 |
| Business definitions (revenue, margin, average order value) | 5 of 10 |
| Time ranges | 4 of 8 |
| Ranking, ratios, subqueries | 5 of 8 |
| The original five (one is also a worked example the model sees) | 4 of 5 |

Repeated failure patterns: a named year (“in 2025”) turned into “the last 12 months” with no end date (6 questions); whole-number division
dropping decimals (2); date filters copied from the worked examples into questions that never asked for them (2); a breakdown asked for but not grouped (1).
The 35 new questions and their reference queries were written and checked against the data before the model saw them. Scoring compares values, in any
row or column order; names are compared when names are the answer (the earlier scorer ignored text, so a wrong list of names could pass).

**Fixes, 3 December** (`app/analytics/periods.py`): named periods ("2025", "Q3 2025", "March 2026", "first half of 2026") are turned into exact
date ranges in the prompt; a query that answers a named period relative to today, or adds a date filter to a question that names no period, is
sent back for repair; integer division is rewritten so ratios keep their decimals; worked examples are shown only when they share the topic and
treat time the same way; a definition is offered only when every word of its term is in the question.

To keep the score honest, 20 new questions (`datasets/nl2sql_holdout.json`, sha256 `b1f12202…0d2`) were written and run on the old code
*before* the fixes and never used to tune them:

| Set | Before | After |
|---|---|---|
| Held-out, 20 questions | 6 of 20 | **11 of 20** |
| The 40 above (the fixes were designed from these) | 26 of 40 | 29 of 40 (8 fixed, 5 newly wrong) |

Median time per question fell from 31–33 s to 19–23 s, because fewer queries need a repair round.
What is left: the model looks values up in the wrong column ("Enterprise" as a region, "APAC" on orders); questions without a date such as
"revenue by customer region" lost a useful join example, because every verified example is about a recent period, and three of them broke
(showing the example with its date filter removed would likely recover them); and a named-year query the model never repaired within three tries.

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
3. **NL to SQL is right about half the time on unseen questions with the local model** (11 of 20). Treat results as drafts to check, and measure further fixes on a new held-out set.
4. **OIDC, S3, MySQL, the Transformers provider and the cross-encoder reranker are implemented but not verified** against a live service. Cross-encoder and Transformers need `requirements-ml.txt`.
5. **Kubernetes manifests render and validate but were not applied** to a cluster. The web image must be rebuilt on an unprivileged nginx for restricted pods.
6. **Judge calibration** is implemented and refuses to run below ten human ratings; none exist yet.
7. **A specialist that asks for approval inside a supervisor** is reported as missing from that report rather than resuming it. Agent and tool nodes do resume.
8. **Circuit breakers are per process.** Share them through Redis before running many replicas.
9. **MCP stdio servers are refused on purpose** (tenant-supplied command lines). MCP OAuth is not implemented; bearer tokens are.
10. **Restricted columns are enforced in the SQL policy**, not by a separate database role.
11. Kafka is deliberately absent (ADR-003).
