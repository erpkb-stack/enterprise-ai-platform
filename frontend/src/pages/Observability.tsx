import { useState } from "react";
import { Bars, Lines } from "@/components/charts";
import { Badge, Empty, Loading, Meter, Page, Section, Select, Stat, StatRow, Table } from "@/components/ui";
import { useGet } from "@/hooks";
import { ago, compact, ms, num, pct, title, usd } from "@/lib/utils";

export default function Observability() {
  const [hours, setHours] = useState(168);
  const o = { refetchInterval: 15000 };
  const { value: s } = useGet<any>(`/observability/summary?hours=${hours}`, o);
  const { value: h } = useGet<any>(`/observability/health?hours=${hours}`, o);
  const { value: t } = useGet<any[]>(`/observability/timeseries?hours=${hours}`, o);
  const { value: usage } = useGet<any[]>("/usage?days=30");
  if (!s || !h || !t) return <Loading />;
  const fmt = (v: string) => new Date(v).toLocaleString(undefined, hours <= 72 ? { hour: "numeric" } : { month: "short", day: "numeric", timeZone: "UTC" });
  const r = h.resources;
  const byAgent = Object.values((usage ?? []).reduce((m: any, u: any) => { const k = u.agent_key || "platform"; m[k] = m[k] ?? { name: k, tokens: 0, requests: 0, cost: 0 }; m[k].tokens += u.input_tokens + u.output_tokens; m[k].requests += u.requests; m[k].cost += u.cost_usd; return m; }, {})).sort((a: any, b: any) => b.tokens - a.tokens) as any[];
  const rate = (v: any) => <span className={v !== null && v < 0.9 ? "text-bad" : ""}>{pct(v)}</span>;
  return (
    <Page wide title="Observability" lede="Aggregated from the same records the traces are made of." actions={<Select aria-label="Time range" className="w-36" value={hours} onChange={(e) => setHours(+e.target.value)}><option value={24}>Last 24 hours</option><option value={168}>Last 7 days</option><option value={720}>Last 30 days</option></Select>}>
      <div className="space-y-4">
        <StatRow><Stat label="Agent p50" value={ms(s.agents.p50_ms)} /><Stat label="Agent p95" value={ms(s.agents.p95_ms)} /><Stat label="Agent p99" value={ms(s.agents.p99_ms)} /><Stat label="First token p50" value={ms(s.models.ttft_p50_ms)} /><Stat label="Model errors" value={num(s.models.failed)} note={`of ${num(s.models.requests)}, ${num(s.models.retries)} retries, ${num(s.models.fallbacks)} fallbacks`} /></StatRow>
        <div className="grid gap-4 lg:grid-cols-2">
          <Section title="Throughput"><Bars data={t} x="t" fmtX={fmt} series={[{ key: "model_calls", label: "Model calls" }, { key: "tool_calls", label: "Tool calls" }]} /></Section>
          <Section title="Errors"><Bars data={t} x="t" fmtX={fmt} series={[{ key: "failed", label: "Agent runs", color: 0 }, { key: "model_errors", label: "Model calls", color: 1 }, { key: "tool_errors", label: "Tool calls", color: 2 }]} /></Section>
          <Section title="Tokens"><Bars data={t} x="t" fmtX={fmt} stacked series={[{ key: "input_tokens", label: "Input" }, { key: "output_tokens", label: "Output" }]} /></Section>
          <Section title="Agent latency">{t.some((x) => x.p50 !== null) ? <Lines data={t.filter((x) => x.p50 !== null)} x="t" fmtX={fmt} fmtY={ms} series={[{ key: "p50", label: "p50" }, { key: "p95", label: "p95" }]} /> : <Empty>No finished runs in this period.</Empty>}</Section>
        </div>
        <div className="grid gap-4 xl:grid-cols-2">
          <Section title="Agent health" flush><Table dense rows={h.agents} keyOf={(a: any) => a.slug} to={(a: any) => `/agents/${a.slug}`} empty="No runs." cols={[{ head: "Agent", cell: (a: any) => a.name }, { head: "Runs", right: true, cell: (a: any) => num(a.runs) }, { head: "Success", right: true, cell: (a: any) => rate(a.success_rate) }, { head: "p95", right: true, cell: (a: any) => ms(a.p95_ms) }, { head: "Last", right: true, cell: (a: any) => ago(a.last_run) }]} /></Section>
          <Section title="Model health" flush><Table dense rows={h.models} keyOf={(m: any) => m.model_name} empty="No calls." cols={[{ head: "Model", cell: (m: any) => m.model_name }, { head: "Calls", right: true, cell: (m: any) => num(m.requests) }, { head: "Success", right: true, cell: (m: any) => rate(m.success_rate) }, { head: "p50", right: true, cell: (m: any) => ms(m.p50_ms) }, { head: "p95", right: true, cell: (m: any) => ms(m.p95_ms) }, { head: "p99", right: true, cell: (m: any) => ms(m.p99_ms) }, { head: "Tokens", right: true, cell: (m: any) => compact(m.tokens) }, { head: "Cost", right: true, cell: (m: any) => usd(m.cost_usd) }]} /></Section>
          <Section title="Tool availability" flush><Table dense rows={h.tools} keyOf={(x: any) => x.tool_name} empty="No calls." cols={[{ head: "Tool", cell: (x: any) => <span className="font-mono text-xs">{x.tool_name}</span> }, { head: "Calls", right: true, cell: (x: any) => num(x.calls) }, { head: "Success", right: true, cell: (x: any) => rate(x.success_rate) }, { head: "Denied", right: true, cell: (x: any) => num(x.denied) }, { head: "p95", right: true, cell: (x: any) => ms(x.p95_ms) }]} /></Section>
          <Section title="Retrieval performance" flush><Table dense rows={h.retrieval} keyOf={(x: any) => x.mode} empty="No searches." cols={[{ head: "Mode", cell: (x: any) => title(x.mode ?? "unknown") }, { head: "Searches", right: true, cell: (x: any) => num(x.n) }, { head: "p50", right: true, cell: (x: any) => ms(x.p50_ms) }, { head: "p95", right: true, cell: (x: any) => ms(x.p95_ms) }, { head: "Passages", right: true, cell: (x: any) => num(x.avg_hits, 1) }]} /></Section>
        </div>
        <div className="grid gap-4 xl:grid-cols-3">
          <Section title="Usage and cost by agent" note="Last 30 days" flush><Table dense rows={byAgent} keyOf={(a) => a.name} empty="No usage." cols={[{ head: "Agent", cell: (a) => a.name }, { head: "Calls", right: true, cell: (a) => num(a.requests) }, { head: "Tokens", right: true, cell: (a) => compact(a.tokens) }, { head: "Cost", right: true, cell: (a) => usd(a.cost) }]} /></Section>
          <Section title="Resources"><div className="space-y-3"><div><div className="mb-1 flex justify-between text-xs"><span>PostgreSQL connections</span></div><Meter value={r.postgres.connections / r.postgres.max_connections} label={`${r.postgres.connections} of ${r.postgres.max_connections}`} /></div>{r.redis && <div><div className="mb-1 text-xs">Redis memory</div><Meter value={r.redis.max_mb ? r.redis.used_mb / r.redis.max_mb : 0} label={`${num(r.redis.used_mb, 1)} of ${num(r.redis.max_mb)} MB`} /></div>}<div><div className="mb-1 text-xs">Host load, 1 minute</div><Meter value={r.api.load_1m / r.api.cpus} label={`${num(r.api.load_1m, 1)} on ${r.api.cpus} CPUs`} /></div><p className="tnum text-xs text-ink-3">Database {num(r.postgres.size_mb, 1)} MB. API peak memory {num(r.api.peak_rss_mb)} MB.</p><div className="flex flex-wrap gap-1.5">{h.queue.map((q: any) => <Badge key={q.kind + q.status} tone={q.status === "failed" ? "bad" : "plain"}>{q.kind} {q.status} {q.n}</Badge>)}</div></div></Section>
          <Section title="Cost opportunities">{h.cost_opportunities.length ? <ul className="space-y-3">{h.cost_opportunities.map((c: any, i: number) => <li key={i}><div className="font-medium">{c.area}</div><p className="text-ink-2">{c.finding}</p><p className="text-xs text-ink-3">{c.action}</p></li>)}</ul> : <p className="text-ink-3">Nothing the data supports yet. Findings appear once an agent has at least five completed runs.</p>}</Section>
        </div>
        {h.errors.length > 0 && <Section title="Errors by cause" flush><Table dense rows={h.errors} keyOf={(e: any) => e.error_code} cols={[{ head: "Code", cell: (e: any) => title(e.error_code) }, { head: "Count", right: true, cell: (e: any) => num(e.n) }, { head: "Last", right: true, cell: (e: any) => ago(e.last) }]} /></Section>}
      </div>
    </Page>
  );
}
