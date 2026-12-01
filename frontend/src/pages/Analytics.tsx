import { Check, CircleSlash, LoaderCircle, Minus } from "lucide-react";
import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { ResultView } from "@/components/charts";
import { Badge, Button, Code, Empty, ErrorNote, Field, Loading, Modal, Page, Section, Select, Status, Table, Tabs, Textarea, type Tone } from "@/components/ui";
import { useAction, useCan, useGet, useRefresh } from "@/hooks";
import { ago, cn, ms, num, title } from "@/lib/utils";
import { api, stream } from "@/services/api";
import type { Insight, Query } from "@/types";

const KIND: Record<string, [string, Tone, string]> = {
  retrieved_fact: ["Retrieved fact", "plain", "Read directly from a row"], calculated_metric: ["Calculated", "accent", "Arithmetic on the rows"], statistical_estimate: ["Statistical estimate", "warn", "A method with stated limits"],
  model_interpretation: ["Model interpretation", "plain", "Written by a language model"], recommendation: ["Recommendation", "plain", "Suggested by a language model"],
};
const EXAMPLES = ["Compare revenue across the last four quarters and identify unusual changes.", "Show the top 10 products by revenue for the previous quarter.", "How many orders were placed per month over the last 12 months?", "What is the average order value by channel?"];

export default function Analytics() {
  const can = useCan();
  const [params, setParams] = useSearchParams();
  const id = params.get("q");
  const refresh = useRefresh();
  const { value: sources } = useGet<any[]>("/data-sources");
  const { value: hist } = useGet<Query[]>("/analytics/queries?page_size=15");
  const { value: q, error } = useGet<Query>(id ? `/analytics/queries/${id}` : null, { refetchInterval: (x) => (["queued", "running"].includes(x.state.data?.data.status ?? "") ? 3000 : false) });
  const [text, setText] = useState("");
  const [source, setSource] = useState("");
  const [tab, setTab] = useState("ask");
  const [sql, setSql] = useState("SELECT region, COUNT(*) AS customers\nFROM customers\nGROUP BY region\nORDER BY customers DESC");
  const [live, setLive] = useState<any[]>([]);
  const [ev, setEv] = useState<Insight | null>(null);
  const [schema, setSchema] = useState(false);
  const ask = useAction((question: string) => api.post<any>("/analytics/ask", { question, data_source: source || null }), { refresh: ["/analytics/queries"], onSuccess: (r) => { setLive([]); setParams({ q: r.id }); } });
  const exec = useAction(() => api.post<Query>("/analytics/execute", { sql, data_source: source || sources![0].id }), { refresh: ["/analytics"], onSuccess: (r) => setParams({ q: r.id }) });
  const check = useAction(() => api.post<any>("/analytics/validate", { sql, data_source: source || sources![0].id }));
  const explore = useAction((kind: string) => api.post<any>("/analytics/explore", { query_id: id, kind }));
  const running = !!q && ["queued", "running"].includes(q.status);
  useEffect(() => {
    if (!id || !running) return;
    const ctl = new AbortController();
    stream("GET", `/analytics/queries/${id}/events`, null, (e) => { if (e.type === "step") setLive((l) => [...l.filter((s) => s.n !== e.step.n), e.step]); if (e.type === "completed" || e.type === "failed") refresh("/analytics"); }, ctl.signal).catch(() => null);
    return () => ctl.abort();
  }, [id, running]); // eslint-disable-line
  useEffect(() => { explore.reset(); }, [id]); // eslint-disable-line
  if (!sources) return <Loading />;
  if (!sources.length) return <Page title="Analytics"><Section><Empty>No database is connected. An administrator can add one with the API at /api/v1/data-sources.</Empty></Section></Page>;
  const steps = q && !running ? q.steps : live;
  const cur = sources.find((s) => s.id === source) ?? sources[0];
  const x = explore.data?.data;
  return (
    <Page wide title="Analytics" lede="Ask in plain language. The query is checked and run read-only, and every statement says how it was obtained.">
      <div className="grid gap-4 xl:grid-cols-[1fr_300px]">
        <div className="min-w-0 space-y-4">
          <Section>
            <Tabs value={tab} onChange={setTab} items={[{ value: "ask", label: "Ask" }, ...(can("analytics.sql") ? [{ value: "sql", label: "Write SQL" }] : [])]} />
            {tab === "ask" ? (
              <form onSubmit={(e) => { e.preventDefault(); ask.mutate(text); }}>
                <Textarea aria-label="Question" rows={2} value={text} placeholder={EXAMPLES[0]} onChange={(e) => setText(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); text && ask.mutate(text); } }} />
                <div className="mt-2 flex flex-wrap items-center gap-2"><Select aria-label="Data source" className="w-56" value={source} onChange={(e) => setSource(e.target.value)}><option value="">Any source</option>{sources.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}</Select><Button onClick={() => setSchema(true)}>View schema</Button><Button type="submit" variant="primary" className="ml-auto" disabled={!text} busy={ask.isPending || running}>Ask</Button></div>
                {!id && <div className="mt-4 flex flex-wrap gap-2">{EXAMPLES.map((e) => <button key={e} type="button" className="rounded-lg border border-line px-3 py-1.5 text-left text-xs text-ink-2 transition-colors hover:border-accent hover:text-ink" onClick={() => { setText(e); ask.mutate(e); }}>{e}</button>)}</div>}
              </form>
            ) : (
              <div><Textarea aria-label="SQL" rows={6} className="font-mono text-xs" value={sql} onChange={(e) => setSql(e.target.value)} /><div className="mt-2 flex flex-wrap items-center gap-2"><Select aria-label="Data source" className="w-56" value={cur.id} onChange={(e) => setSource(e.target.value)}>{sources.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}</Select><Button onClick={() => setSchema(true)}>View schema</Button><Button className="ml-auto" busy={check.isPending} onClick={() => check.mutate()}>Check only</Button><Button variant="primary" busy={exec.isPending} onClick={() => exec.mutate()}>Run read-only</Button></div>{(exec.error ?? check.error) && <div className="mt-3"><ErrorNote error={(exec.error ?? check.error)!} /></div>}{check.data && <ul className="mt-3 space-y-0.5 text-xs text-ink-2">{check.data.data.checks.map((c: any) => <li key={c.check} className="flex gap-2"><Check className="size-3.5 text-good" />{c.check} <span className="text-ink-3">{c.detail}</span></li>)}<li className="text-ink-3">Estimated cost {num(check.data.data.estimated_cost)}</li></ul>}</div>
            )}
          </Section>
          {error && <ErrorNote error={error} />}
          {q && <>
            <Section title={q.question} note={running ? "Working" : `${num(q.row_count)} rows in ${ms(q.latency_ms)}`} actions={<><Status value={q.status} />{q.trace_id && <Link className="text-xs text-accent hover:underline" to={`/traces/${q.trace_id}`}>Trace</Link>}</>}>
              {q.status === "failed" && <ErrorNote error={new Error(q.error ?? "Failed")} />}
              {running && <Loading label="The local model writes SQL at a few tokens per second. This can take a minute or two." />}
              {q.status === "completed" && <ResultView columns={q.columns} rows={q.rows} chart={q.chart} />}
              {q.status === "completed" && q.rows.length > 1 && <div className="mt-3 flex flex-wrap items-center gap-2"><span className="text-xs text-ink-3">Look further</span>{["summary", "outliers", "correlation", "forecast"].map((k) => <Button key={k} size="sm" onClick={() => explore.mutate(k)}>{title(k)}</Button>)}</div>}
              {x && <Code className="mt-2">{x.forecast === null ? x.reason : JSON.stringify(x, (_, v) => (typeof v === "number" ? Math.round(v * 1000) / 1000 : v), 2)}</Code>}
            </Section>
            {q.insights.length > 0 && <Section title="Findings" flush><ul className="divide-y divide-line">{q.insights.map((i) => { const [l, t, h] = KIND[i.kind]; return <li key={i.id} className="flex flex-wrap items-start gap-x-4 gap-y-1 px-5 py-2.5"><span className="w-36 shrink-0" title={h}><Badge tone={t}>{l}</Badge></span><span className={cn("min-w-48 flex-1", i.kind.startsWith("model") || i.kind === "recommendation" ? "text-ink-2" : "", i.evidence.unavailable && "text-ink-3")}>{i.text}</span><button type="button" className="text-xs text-accent hover:underline" onClick={() => setEv(i)}>Evidence</button></li>; })}</ul></Section>}
            <Section title="How this was answered"><ol className="space-y-1">{steps.map((s) => <li key={s.n} className="flex gap-3 text-[13px]"><span className="mt-0.5">{s.status === "ok" ? <Check className="size-4 text-good" /> : s.status === "failed" ? <CircleSlash className="size-4 text-bad" /> : <Minus className="size-4 text-ink-3" />}</span><span className="w-52 shrink-0">{s.n}. {s.name}</span><span className={cn("min-w-0 text-ink-3", s.status === "failed" && "text-bad")}>{s.detail}</span><span className="tnum ml-auto text-xs text-ink-3">{ms(s.at_ms)}</span></li>)}{running && <li className="flex gap-3 text-ink-3"><LoaderCircle className="size-4 animate-spin" />Working</li>}</ol>{q.sql && <Code className="mt-4">{q.sql}</Code>}</Section>
          </>}
        </div>
        <Section title="Your questions" flush className="self-start"><Table dense rows={hist} keyOf={(r) => r.id} onRow={(r) => setParams({ q: r.id })} empty="Nothing asked yet." cols={[{ head: "Question", cell: (r) => <div className="py-1"><div className="line-clamp-2">{r.question}</div><div className="text-xs text-ink-3">{r.status === "failed" ? <span className="text-bad">Failed</span> : `${num(r.row_count)} rows`}, {ago(r.created_at)}</div></div> }]} /></Section>
      </div>
      <Modal wide open={!!ev} onClose={() => setEv(null)} title="Evidence">{ev && q && <><p>{ev.text}</p><p className="text-xs text-ink-3">{KIND[ev.kind][2]}.</p>{ev.evidence.formula && <Field label="Calculation"><Code>{ev.evidence.formula}{"\n"}{JSON.stringify(ev.evidence.inputs)}</Code></Field>}{ev.evidence.method && <Field label={`Method${ev.evidence.n ? `, ${ev.evidence.n} points` : ""}`}><Code>{ev.evidence.method}{ev.evidence.detail ? `\n${JSON.stringify(ev.evidence.detail, null, 1)}` : ""}</Code></Field>}{ev.evidence.rows && <Field label="Source rows"><Code>{[q.columns.join(" | "), ...ev.evidence.rows.map((r: number) => q.rows[r]?.join(" | "))].join("\n")}</Code></Field>}{ev.evidence.model && <Field label={`Written by ${ev.evidence.model} from these computed findings`}><Code>{(ev.evidence.based_on ?? []).map((n: number) => `- ${q.insights[n]?.text}`).join("\n")}{ev.evidence.discarded_unsupported?.length ? `\n\nRemoved because the data does not contain these figures:\n${ev.evidence.discarded_unsupported.join("\n")}` : ""}</Code></Field>}<Field label="SQL"><Code>{q.sql}</Code></Field></>}</Modal>
      <Modal wide open={schema} onClose={() => setSchema(false)} title={cur.name}><p className="text-ink-2">{cur.description}</p><p className="text-xs text-ink-3">Row limit {num(cur.policy.row_limit)}, cost limit {num(cur.policy.max_cost)}, timeout {cur.policy.timeout_s}s. Restricted: {cur.policy.sensitive_columns?.join(", ") || "none"}.</p>{Object.entries<any>(cur.schema_cache.tables ?? {}).map(([t, d]) => <div key={t}><div className="font-mono text-xs font-medium">{t}</div><Code>{Object.entries(d.columns).map(([c, ty]) => `${c} ${ty}`).join(", ")}{d.foreign_keys.map((f: any) => `\n${f.columns[0]} → ${f.ref_table}.${f.ref_columns[0]}`).join("")}</Code></div>)}{cur.semantic_layer.glossary && <div><div className="mb-1 text-xs font-medium text-ink-2">Business definitions</div><Code>{Object.entries(cur.semantic_layer.glossary).map(([k, v]) => `${k}: ${v}`).join("\n")}</Code></div>}</Modal>
    </Page>
  );
}
