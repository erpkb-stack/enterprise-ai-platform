import { useEffect, useMemo, useState } from "react";
import { useNavigate, useParams, useSearchParams } from "react-router-dom";
import { Badge, Button, Code, Empty, ErrorNote, Input, KV, Loading, Page, Pager, Section, Select, Stat, StatRow, Status, Table } from "@/components/ui";
import { showError, useGet } from "@/hooks";
import { ago, cn, ms, num, title, when } from "@/lib/utils";
import { api } from "@/services/api";
import type { Execution, Span } from "@/types";

const COLOR: Record<string, string> = { model: "var(--s1)", embedding: "var(--s1)", tool: "var(--s2)", mcp: "var(--s2)", retrieval: "var(--s3)", memory: "var(--s3)", context: "var(--s3)", routing: "var(--s4)", orchestration: "var(--s4)", workflow_node: "var(--s4)" };
export default function Traces() {
  const { id } = useParams();
  const [params] = useSearchParams();
  const nav = useNavigate();
  const ex = params.get("execution");
  useEffect(() => { if (ex) api.get<Execution>(`/executions/${ex}`).then((r) => r.data.trace_id && nav(`/traces/${r.data.trace_id}`, { replace: true }), showError); }, [ex, nav]);
  return id ? <Trace id={id} /> : <List />;
}
function List() {
  const [page, setPage] = useState(1);
  const [kind, setKind] = useState("");
  const [status, setStatus] = useState("");
  const [q, setQ] = useState("");
  const { value: rows, meta } = useGet<Span[]>(`/observability/traces?page=${page}&kind=${kind}&status=${status}&q=${encodeURIComponent(q)}`, { refetchInterval: 8000 });
  return (
    <Page wide title="Traces" lede="The full path of every request: routing, retrieval, model calls, tools and people." actions={<><Input aria-label="Find a trace" className="w-56" placeholder="Name or trace ID" value={q} onChange={(e) => { setQ(e.target.value); setPage(1); }} /><Select aria-label="Kind" className="w-36" value={kind} onChange={(e) => { setKind(e.target.value); setPage(1); }}><option value="">All kinds</option>{["agent", "workflow", "analytics", "evaluation", "ingestion", "retrieval", "tool", "mcp"].map((k) => <option key={k} value={k}>{title(k)}</option>)}</Select><Select aria-label="Outcome" className="w-32" value={status} onChange={(e) => { setStatus(e.target.value); setPage(1); }}><option value="">Any outcome</option><option value="ok">OK</option><option value="error">Error</option><option value="waiting">Waiting</option></Select></>}>
      <Section flush><Table rows={rows} keyOf={(r) => r.id} to={(r) => `/traces/${r.trace_id}`} empty="No traces match." cols={[{ head: "Operation", cell: (r) => <div><span className="font-medium">{r.name}</span><div className="line-clamp-1 max-w-[70ch] text-xs text-ink-3">{r.withheld ? "Restricted" : (r.attributes.input ?? r.attributes.question ?? r.attributes.query ?? "")}</div></div> }, { head: "Outcome", cell: (r) => <Status value={r.attributes.status && r.attributes.status !== "completed" ? r.attributes.status : r.status} /> }, { head: "Spans", right: true, cell: (r) => num(r.spans) }, { head: "Model calls", right: true, cell: (r) => num(r.model_calls) }, { head: "Tool calls", right: true, cell: (r) => num(r.tool_calls) }, { head: "Errors", right: true, cell: (r) => (r.errors ? <span className="text-bad">{r.errors}</span> : 0) }, { head: "Duration", right: true, cell: (r) => ms(r.duration_ms) }, { head: "When", right: true, cell: (r) => ago(r.started_at) }]} /><Pager meta={meta} page={page} onPage={setPage} /></Section>
    </Page>
  );
}
function Trace({ id }: { id: string }) {
  const { value: spans, error } = useGet<Span[]>(`/observability/traces/${id}`);
  const [sel, setSel] = useState<string | null>(null);
  const tree = useMemo(() => {
    if (!spans) return null;
    const kids = new Map<string | null, Span[]>();
    const ids = new Set(spans.map((s) => s.span_id));
    for (const s of spans) { const p = s.parent_span_id && ids.has(s.parent_span_id) ? s.parent_span_id : null; kids.set(p, [...(kids.get(p) ?? []), s]); }
    const rows: { s: Span; depth: number }[] = [];
    const walk = (p: string | null, d: number) => { for (const s of kids.get(p) ?? []) { rows.push({ s, depth: d }); walk(s.span_id, d + 1); } };
    walk(null, 0);
    const t0 = Math.min(...spans.map((s) => +new Date(s.started_at)));
    const t1 = Math.max(...spans.map((s) => +new Date(s.started_at) + s.duration_ms));
    return { rows, t0, total: Math.max(1, t1 - t0) };
  }, [spans]);
  if (error) return <Page title="Trace"><ErrorNote error={error} /></Page>;
  if (!spans || !tree) return <Loading />;
  const root = tree.rows[0].s;
  const cur = spans.find((s) => s.span_id === sel) ?? root;
  const sum = (k: string) => spans.filter((s) => s.kind === "model").reduce((a, s) => a + (s.attributes[k] ?? 0), 0);
  return (
    <Page wide title={root.name} lede={root.attributes.input ?? root.attributes.question} actions={<Button onClick={() => history.back()}>Back</Button>}>
      {root.withheld && <p className="mb-4 rounded-lg bg-accent-soft px-3 py-2 text-[13px] text-accent">This used a restricted document, so its contents are shown only to the person who ran it. Timing, cost and status are still here.</p>}
      <StatRow className="mb-4"><Stat label="Total" value={ms(tree.total)} note={when(root.started_at)} /><Stat label="Spans" value={num(spans.length)} note={`${spans.filter((s) => s.status === "error").length} with errors`} /><Stat label="Model time" value={ms(spans.filter((s) => s.kind === "model").reduce((a, s) => a + (s.attributes.latency_ms ?? s.duration_ms), 0))} note={`${spans.filter((s) => s.kind === "model").length} calls`} /><Stat label="Tokens" value={num(sum("input_tokens") + sum("output_tokens"))} note={`${num(sum("input_tokens"))} in, ${num(sum("output_tokens"))} out`} /><Stat label="Tool calls" value={num(spans.filter((s) => s.kind === "tool").length)} /></StatRow>
      <div className="grid gap-4 xl:grid-cols-[1fr_380px]">
        <Section flush title="Timeline">
          <ol className="pb-3">{tree.rows.map(({ s, depth }) => {
            const left = ((+new Date(s.started_at) - tree.t0) / tree.total) * 100;
            return (
              <li key={s.id}><button type="button" onClick={() => setSel(s.span_id)} className={cn("grid w-full grid-cols-[minmax(140px,300px)_1fr_72px] items-center gap-3 px-5 py-1 text-left transition-colors hover:bg-hover", cur.span_id === s.span_id && "bg-hover")}>
                <span className="flex min-w-0 items-center gap-1.5" style={{ paddingLeft: depth * 14 }}><span className="truncate">{s.name}</span>{s.status === "error" && <Badge tone="bad">Error</Badge>}{s.status === "waiting" && <Badge tone="warn">Waiting</Badge>}</span>
                <span className="relative h-4"><span className="absolute inset-y-1 min-w-[3px] rounded-[3px]" style={{ left: `${Math.min(left, 99.4)}%`, width: `${Math.max(0.3, Math.min((s.duration_ms / tree.total) * 100, 100 - left))}%`, background: s.status === "error" ? "var(--bad)" : (COLOR[s.kind] ?? "var(--ink-3)") }} /></span>
                <span className="tnum text-right text-xs text-ink-3">{ms(s.duration_ms)}</span>
              </button></li>
            );
          })}</ol>
          <div className="flex flex-wrap gap-4 border-t border-line px-5 py-2.5 text-xs text-ink-2">{[["Model", "var(--s1)"], ["Tool", "var(--s2)"], ["Retrieval, memory, context", "var(--s3)"], ["Routing, orchestration", "var(--s4)"]].map(([l, c]) => <span key={l} className="flex items-center gap-1.5"><span className="size-2 rounded-full" style={{ background: c }} />{l}</span>)}</div>
        </Section>
        <Section title={cur.name} className="self-start xl:sticky xl:top-4">
          <KV items={[["Kind", title(cur.kind)], ["Status", <Status value={cur.status} />], ["Duration", ms(cur.duration_ms)], ["Started", new Date(cur.started_at).toLocaleTimeString()]]} />
          <div className="mt-4 space-y-3">{Object.entries(cur.attributes).filter(([, v]) => v !== null && v !== "").map(([k, v]) => { const t = typeof v === "string" ? v : typeof v === "number" ? num(v, 3) : Array.isArray(v) ? v.map((x) => (typeof x === "object" ? JSON.stringify(x) : x)).join("\n") : JSON.stringify(v, null, 1); return t ? <div key={k}><div className="mb-0.5 text-xs text-ink-3">{title(k)}</div>{t.length > 50 || t.includes("\n") ? <Code>{t}</Code> : <div className="break-words">{t}</div>}</div> : null; })}{!Object.keys(cur.attributes).length && <Empty>No attributes.</Empty>}</div>
          <p className="mt-4 break-all font-mono text-[11px] text-ink-3">{cur.trace_id}</p>
        </Section>
      </div>
    </Page>
  );
}
