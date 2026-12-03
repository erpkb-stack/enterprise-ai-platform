// API payloads. Nullable numbers mean "not measured" and must render as such, never as zero.
export type Num = number | null;
export interface Meta { request_id: string; page?: number; page_size?: number; total?: number }
export interface Me { id: string; email: string; name: string; organization: { id: string; name: string }; roles: string[]; permissions: string[] }
export interface AgentStats { executions: number; success_rate: Num; p50_ms: Num; last_run: string | null }
export interface AgentConfig {
  instructions: string;
  model_settings: { model: string; fallbacks: string[]; temperature: number; max_tokens: number; timeout_s: number; priority: string; min_quality: number; max_cost_usd: Num };
  tools: string[]; mcp_servers: string[];
  memory_config: { enabled: boolean; recall_types: string[]; recall_limit: number; history_turns: number; store_episodes: boolean };
  context_config: { retrieval: string; knowledge_bases: string[]; overrides: Record<string, unknown>; max_context_tokens: number; require_citations: boolean };
  security_policy: { block_on_injection: boolean; redact_pii_output: boolean; redact_pii_input: boolean; require_approval_tools: string[] };
  evaluation_profile: { dataset: string | null; thresholds: Record<string, number>; gate_publish: boolean };
  execution_config: { max_tool_rounds: number; max_tool_calls: number; timeout_s: number; tool_routing: string; max_concurrent: number };
}
export interface Agent {
  id: string; name: string; slug: string; description: string; domain: string; status: string; current_version: number; updated_at: string;
  stats: AgentStats | null; deployments: Record<string, number>; tools: string[]; mcp_servers: string[]; model: string | null; config: AgentConfig;
}
export interface Citation { n: number; chunk_id: string; document_id: string; title: string; heading: string; content: string; context: string; score: number; page: Num; cited?: boolean; ranks: Record<string, unknown> }
export interface Claim { text: string; citations: number[]; support: number; grounded: boolean; citation_support: Num }
export interface Artifact { type: string; [k: string]: any }
export interface Approval { id: string; kind: string; title: string; payload: Record<string, any>; status: string; requester?: string; created_at: string; comment: string; agent_execution_id: string | null; workflow_execution_id: string | null; withheld?: boolean }
export interface Execution {
  id: string; agent_id: string; agent_name: string; agent_slug: string; version: number; status: string; input: string; output: string | null; citations: Citation[];
  artifacts: Artifact[]; routing: Record<string, any>; flags: string[]; model_name: string | null; input_tokens: number; output_tokens: number; cost_usd: Num;
  latency_ms: Num; ttft_ms: Num; tool_calls: number; error: string | null; error_code: string | null; trace_id: string | null; created_at: string;
  tool_executions?: any[]; model_requests?: any[]; approvals?: Approval[];
}
export interface WfNode { key: string; type: string; label: string; config: Record<string, any>; x: number; y: number }
export interface WfEdge { source: string; target: string; branch: string | null }
export interface Workflow { id: string; name: string; description: string; version: number; nodes: number; runs: number; completed: number; last_run: string | null; definition: { nodes: WfNode[]; edges: WfEdge[] } }
export interface WfExecution { id: string; workflow_id: string; workflow_name: string; status: string; input: Record<string, any>; output: Record<string, any>; node_states: Record<string, any>; withheld?: boolean; error: string | null; latency_ms: Num; trace_id: string | null; created_at: string; approvals: Approval[]; agent_executions: Execution[] }
export interface Tool { id: string; name: string; description: string; kind: string; input_schema: any; config: any; risk: string; requires_approval: boolean; permission_code: string; timeout_s: number; enabled: boolean; server: string | null; permitted: boolean; stats: { calls: number; success_rate: number; p50_ms: Num } | null }
export interface McpServer { id: string; name: string; description: string; url: string; auth_type: string; status: string; status_detail: string; server_info: any; resources: any[]; prompts: any[]; enabled: boolean; last_connected_at: string | null; tools: Tool[] }
export interface Provider { id: string; name: string; kind: string; base_url: string; enabled: boolean; configured: boolean; health: string; health_detail: string; checked_at: string | null; models: number; env_key: string | null }
export interface Model { id: string; name: string; display_name: string; provider: string; provider_kind: string; provider_id: string; capabilities: string[]; context_window: number; quality_tier: number; cost_input_per_m: Num; cost_output_per_m: Num; enabled: boolean; configured: boolean; stats: any }
export interface Kb { id: string; name: string; description: string; pipeline: any; pipeline_effective: any; documents: number; chunks: number; bytes: number; failed: number; visibility: string; readable: boolean; can_share: boolean }
export interface Budget {
  id: string; name: string; scope: string; scope_id: string | null; subject: string; period: "day" | "month"; limit_usd: Num; limit_tokens: Num; mode: "block" | "warn"; warn_percent: number; unpriced: string; enabled: boolean;
  usage: { cost_usd: number; tokens: number; requests: number; unpriced_requests: number; blocked_requests: number; reserved_usd: number; reserved_tokens: number; percent: number; resets_on: string };
}
export interface Doc { id: string; title: string; source_type: string; source_uri: string; status: string; error: string | null; chunk_count: number; size_bytes: number; meta: any; created_at: string; visibility: string; readable: boolean; can_share: boolean }
export interface Mem { id: string; type: string; content: string; importance: number; version: number; provenance: any; expires_at: string | null; created_at: string; access_count?: number; score?: number; similarity?: number; recency?: number }
export interface Insight { id: string; kind: string; text: string; evidence: any }
export interface Query { id: string; question: string; sql: string; status: string; steps: any[]; columns: string[]; rows: any[][]; row_count: number; chart: any; summary: any; estimated_cost: Num; latency_ms: Num; error: string | null; trace_id: string | null; insights: Insight[]; created_at: string }
export interface Span { id: string; trace_id: string; span_id: string; parent_span_id: string | null; name: string; kind: string; status: string; started_at: string; duration_ms: number; attributes: Record<string, any>; withheld?: boolean; spans?: number; errors?: number; model_calls?: number; tool_calls?: number }
