import { Link } from "react-router-dom";
import { Panel } from "@/components/ui";
import { cn, compact, ms, num, pct, plural, title, usd } from "@/lib/utils";
import type { Agent, Provider } from "@/types";

const Wire = ({ up }: { up?: boolean }) => (
  <div aria-hidden className="mx-auto flex h-5 w-full max-w-[86%] justify-around">{[0, 1, 2, 3, 4].map((i) => <span key={i} className={cn("w-px border-l border-dashed border-line-strong", up && "border-solid")} />)}</div>
);
const Cell = ({ to, label, value, sub }: { to: string; label: string; value: string; sub?: string }) => (
  <Link to={to} className="min-w-0 rounded-lg border border-line bg-panel px-3 py-2 transition-colors hover:border-accent">
    <div className="truncate text-[12.5px] font-medium">{label}</div><div className="tnum truncate text-xs text-ink-3">{value}{sub && ` ${sub}`}</div>
  </Link>
);
const Row = ({ label, children, cols }: { label: string; children: any; cols: string }) => (
  <div><div className="mb-1.5 text-center text-xs font-medium text-ink-2">{label}</div><div className={cn("grid gap-2", cols)}>{children}</div></div>
);

/** The platform as it stands now. Every label is a live record or count, and every cell opens the thing it names. */
export default function PlatformMap({ s, agents, providers }: { s: any; agents: Agent[]; providers: Provider[] }) {
  const inv = s.inventory;
  const local = providers.find((p) => p.kind === "ollama");
  const hosted = providers.filter((p) => ["anthropic", "gemini", "openai_compatible", "huggingface"].includes(p.kind));
  const ready = hosted.filter((p) => p.configured);
  const outcomes: [string, string, string][] = [
    ["Work completed", `${num(s.agents.completed)} runs`, s.agents.success_rate === null ? "No finished runs yet" : `${pct(s.agents.success_rate)} finished without error`],
    ["Evidence", s.retrieval.grounded_rate === null ? "Not measured" : `${pct(s.retrieval.grounded_rate)} grounded`, s.retrieval.samples ? `Claims checked in ${num(s.retrieval.samples)} answers` : "Ask a sourced question to measure it"],
    ["Cost", s.models.cost_usd === null ? "No priced usage" : usd(s.models.cost_usd), `${compact(s.models.input_tokens + s.models.output_tokens)} tokens${s.models.unpriced_requests ? `, ${s.models.unpriced_requests} calls unpriced` : ""}`],
    ["Control", `${num(inv.audit)} audited actions`, `${num(s.tools.denied)} tool calls denied, ${num(inv.approvals)} awaiting review`],
  ];
  return (
    <div className="grid gap-4 xl:grid-cols-[1fr_250px]">
      <Panel className="bg-transparent p-4 sm:p-5">
        <div className="mx-auto grid max-w-2xl grid-cols-4 gap-2">
          {[["/playground", "Web"], ["/settings", "REST API"], ["/settings", "Python SDK"], ["/settings", "Webhooks"]].map(([to, l]) => <Link key={l} to={to} className="rounded-lg border border-line bg-panel py-1.5 text-center text-[12.5px] transition-colors hover:border-accent">{l}</Link>)}
        </div>
        <Wire />
        <Link to="/workflows" className="flex flex-wrap items-center justify-between gap-x-6 gap-y-1 rounded-xl bg-[#1d1e21] px-5 py-3.5 text-white transition-colors hover:bg-[#292a2e] dark:bg-raised">
          <span className="text-[17px] font-semibold tracking-tight">Agent orchestrator</span>
          <span className="text-xs text-white/65">Plan, route, coordinate, monitor, improve</span>
          <span className="tnum text-xs text-white/85">{num(inv.workflows)} workflows, {num(s.workflows.active)} running, {num(s.workflows.waiting)} waiting</span>
        </Link>
        <Wire up />
        <Row label="Agents" cols="grid-cols-2 sm:grid-cols-4">
          {agents.slice(0, 8).map((a) => (
            <Link key={a.id} to={`/agents/${a.slug}`} className="flex min-w-0 flex-col rounded-lg border border-line bg-panel px-3 py-2.5 transition-colors hover:border-accent">
              <span className="truncate font-medium">{a.name}</span>
              <span className="mt-0.5 line-clamp-2 text-xs leading-4 text-ink-3">{a.description}</span>
              <span className="tnum mt-auto pt-2 text-[11.5px] text-ink-2">{a.stats ? `${plural(a.stats.executions, "run")}, ${pct(a.stats.success_rate)}` : "Not run yet"}</span>
            </Link>
          ))}
        </Row>
        <Wire />
        <Row label="Tools and integrations" cols="grid-cols-2 sm:grid-cols-4">
          <Cell to="/tools" label="Tools" value={`${num(inv.tools)} enabled`} />
          <Cell to="/mcp" label="MCP servers" value={`${num(inv.mcp)} of ${num(inv.mcp_total)} connected`} />
          <Cell to="/analytics" label="Databases" value={`${num(inv.sources)} sources`} />
          <Cell to="/knowledge" label="Documents" value={num(inv.documents)} sub={`in ${num(inv.chunks)} passages`} />
        </Row>
        <Wire up />
        <Row label="Model execution" cols="grid-cols-1 sm:grid-cols-[1fr_auto_1fr_1fr]">
          <Cell to="/models" label={`Local: ${local?.name ?? "none"}`} value={local ? (local.health === "unknown" ? "Not checked yet" : title(local.health)) : "Not configured"} />
          <div className="hidden items-center text-center text-[11px] leading-3 text-ink-3 sm:flex">on error<br />or timeout →</div>
          <Cell to="/models" label="Fallback: hosted models" value={ready.length ? ready.map((p) => p.name).join(", ") : `${hosted.length} adapters, none configured`} />
          <Cell to="/settings" label="Guardrails" value="Injection, PII, approvals" />
        </Row>
        <Wire />
        <Row label="Enterprise foundation" cols="grid-cols-2 sm:grid-cols-5">
          <Cell to="/users" label="Access control" value="RBAC, tenant isolation" />
          <Cell to="/memory" label="Shared knowledge" value={`${num(inv.shared_memory)} facts`} />
          <Cell to="/observability" label="Monitoring" value={`p95 ${ms(s.agents.p95_ms)}`} />
          <Cell to="/settings" label="Audit" value={`${num(inv.audit)} events`} />
          <Cell to="/evaluation" label="Evaluation" value={`${num(inv.datasets)} datasets`} />
        </Row>
      </Panel>
      <Panel className="flex flex-col divide-y divide-line">
        <h2 className="px-5 py-4 text-[15px] font-semibold">Outcomes</h2>
        {outcomes.map(([k, v, n]) => <div key={k} className="flex flex-1 flex-col justify-center px-5 py-4"><div className="text-xs text-ink-2">{k}</div><div className="mt-0.5 text-lg font-semibold leading-6 tracking-tight">{v}</div><div className="mt-0.5 text-xs text-ink-3">{n}</div></div>)}
      </Panel>
    </div>
  );
}
