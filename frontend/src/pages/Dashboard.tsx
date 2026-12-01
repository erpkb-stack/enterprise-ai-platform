import { useState } from "react";
import { Bars, Lines } from "@/components/charts";
import { Empty, ErrorNote, Loading, Page, Section, Select, Stat, StatRow, Status, Table } from "@/components/ui";
import PlatformMap from "@/features/PlatformMap";
import { useGet, useMe } from "@/hooks";
import { ago, compact, ms, num, pct, usd } from "@/lib/utils";
import type { Agent, Execution, Provider } from "@/types";

export default function Dashboard() {
  const [hours, setHours] = useState(168);
  const { value: me } = useMe();
  const { value: s, error, refetch } = useGet<any>(`/observability/summary?hours=${hours}`, { refetchInterval: 10000 });
  const { value: series } = useGet<any[]>(`/observability/timeseries?hours=${hours}`, { refetchInterval: 30000 });
  const { value: agents } = useGet<Agent[]>("/agents?status=active&page_size=50");
  const { value: providers } = useGet<Provider[]>("/providers");
  const { value: recent } = useGet<Execution[]>("/executions?page_size=6", { refetchInterval: 10000 });
  if (error) return <Page title="Dashboard"><ErrorNote error={error} retry={refetch} /></Page>;
  if (!s || !agents || !providers) return <Loading />;
  const fmt = (v: string) => new Date(v).toLocaleString(undefined, hours <= 72 ? { hour: "numeric" } : { month: "short", day: "numeric", timeZone: "UTC" });
  const any = series?.some((r) => r.completed || r.failed);
  const bench = s.retrieval.benchmark;
  return (
    <Page wide title={me ? me.organization.name : "Dashboard"} lede="What your agents did, what it cost, and whether it can be trusted."
      actions={<Select aria-label="Time range" className="w-36" value={hours} onChange={(e) => setHours(+e.target.value)}><option value={24}>Last 24 hours</option><option value={168}>Last 7 days</option><option value={720}>Last 30 days</option></Select>}>
      <div className="space-y-4">
        <StatRow>
          <Stat label="Agents" value={num(s.inventory.agents)} note={`${num(s.inventory.workflows)} workflows`} to="/agents" />
          <Stat label="Active now" value={num(s.agents.active + s.workflows.active)} note={`${num(s.agents.waiting + s.workflows.waiting)} waiting for a person`} to="/approvals" />
          <Stat label="Workflows succeeded" value={num(s.workflows.completed)} note={`${num(s.workflows.failed)} failed`} to="/workflows" />
          <Stat label="Agent success rate" value={pct(s.agents.success_rate)} note={`${num(s.agents.completed)} completed, ${num(s.agents.failed)} failed`} to="/observability" />
          <Stat label="Average latency" value={ms(s.agents.avg_ms)} note={`p95 ${ms(s.agents.p95_ms)}`} to="/observability" />
        </StatRow>
        <StatRow>
          <Stat label="Tokens used" value={compact(s.models.input_tokens + s.models.output_tokens)} note={`${compact(s.models.input_tokens)} in, ${compact(s.models.output_tokens)} out`} to="/models" />
          <Stat label="Estimated cost" value={s.models.cost_usd === null ? "–" : usd(s.models.cost_usd)} note={s.models.unpriced_requests ? `${num(s.models.unpriced_requests)} calls have no price` : "Local models cost nothing per token"} to="/models" />
          <Stat label="Grounded answers" value={pct(s.retrieval.grounded_rate)} note={s.retrieval.samples ? `${num(s.retrieval.samples)} answers checked` : "Not measured yet"} to="/evaluation" />
          <Stat label="Retrieval recall" value={bench ? pct(bench.recall_at_k) : "–"} note={bench ? `MRR ${num(bench.mrr, 2)}, ${ago(s.retrieval.benchmark_at)}` : "Run the retrieval benchmark"} to="/evaluation" />
          <Stat label="Tool success" value={pct(s.tools.success_rate)} note={`${num(s.tools.calls)} calls, ${num(s.tools.denied)} denied`} to="/tools" />
        </StatRow>
        <PlatformMap s={s} agents={agents} providers={providers} />
        <div className="grid gap-4 lg:grid-cols-2">
          <Section title="Executions">{any ? <Bars data={series!} x="t" fmtX={fmt} stacked series={[{ key: "completed", label: "Completed", color: 0 }, { key: "failed", label: "Failed", color: 1 }]} /> : <Empty>No executions in this period.</Empty>}</Section>
          <Section title="Latency">{any ? <Lines data={series!.filter((r) => r.p50 !== null)} x="t" fmtX={fmt} fmtY={ms} series={[{ key: "p50", label: "p50" }, { key: "p95", label: "p95" }]} /> : <Empty>No executions in this period.</Empty>}</Section>
        </div>
        <Section title="Recent executions" flush>
          <Table rows={recent} keyOf={(r) => r.id} to={(r) => (r.trace_id ? `/traces/${r.trace_id}` : "/traces")} empty="Run an agent in the playground to see it here."
            cols={[{ head: "Agent", cell: (r) => <span className="font-medium">{r.agent_name}</span> }, { head: "Request", cell: (r) => <span className="line-clamp-1 max-w-[46ch] text-ink-2">{r.input}</span> }, { head: "Status", cell: (r) => <Status value={r.status} /> }, { head: "Model", cell: (r) => <span className="text-ink-2">{r.model_name ?? "–"}</span> }, { head: "Tokens", right: true, cell: (r) => num(r.input_tokens + r.output_tokens) }, { head: "Latency", right: true, cell: (r) => ms(r.latency_ms) }, { head: "When", right: true, cell: (r) => <span className="text-ink-3">{ago(r.created_at)}</span> }]} />
        </Section>
      </div>
    </Page>
  );
}
