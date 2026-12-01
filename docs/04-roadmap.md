# Implementation roadmap

| Order | Deliverable | Exit test |
|---|---|---|
| P0 | Auth, RLS schema, API envelope, UI shell | register → sign in → cross-tenant read denied by the database |
| P0 | Gateway + agent runtime | a real LLM answers and calls a tool |
| P1 | MCP, RAG, NL→SQL, orchestration | the first four scenarios run |
| P2 | Evaluation, observability, SDK | scenario five; traces explorable |
| – | Hardening | security, performance, Docker and Playwright suites |
