# The five scenarios

Run all of them: `backend/.venv/bin/python scripts/run_scenarios.py`. Or use the UI as described. Timings depend on your hardware; measured results
are in [07-status.md](07-status.md).

**1. Enterprise research.** Playground, *Research Agent*. Retrieval, rerank, cited summary. Click a citation to read its passage; open the checks to see support per claim.

**2. Business analytics.** Playground, *Business Analyst*, or the Analytics screen for the twelve recorded steps. The demo warehouse contains an EMEA-driven fall two
quarters ago; the platform should flag that quarter and the rebound, and say that four points are indicative only.

**3. Multi-agent investigation.** Workflow *Performance investigation*. Three specialists query real telemetry in parallel; the supervisor combines them. The planted cause is
migration 0187 dropping `orders_customer_ref_idx`. Open each specialist's evidence and the trace.

**4. MCP integration.** Playground, *Project Assistant*. Discovery (MCP servers screen), permission check, call over Streamable HTTP with bearer auth, audit entry
(`tool.execute`, kind `mcp`). Asking to post an update instead pauses for approval.

**5. Agent quality.** Evaluation, *Compare versions*, research-agent v1 against v2 on *Halden knowledge QA*. v2 forbids specifics. Then ask the *Quality Analyst*
whether the change reduced quality: the verdict is computed and quoted verbatim; the model only describes the metrics.
