import { Link } from "react-router-dom";
import { Fragment, useState, type ReactNode } from "react";
import { ResultView } from "@/components/charts";
import { Badge, Code, Modal } from "@/components/ui";
import { useGet } from "@/hooks";
import { ms, pct } from "@/lib/utils";
import type { Artifact, Citation, Claim, Query } from "@/types";

/** Minimal, safe rendering: paragraphs, bullets, bold and citation markers. Model output never becomes HTML. */
export function Prose({ text, onCite }: { text: string; onCite?: (n: number) => void }) {
  const inline = (s: string): ReactNode[] =>
    s.split(/(\*\*[^*]+\*\*|`[^`]+`|\[\d{1,2}\])/g).map((p, i) => {
      const c = /^\[(\d{1,2})\]$/.exec(p);
      if (c && onCite) return <button key={i} type="button" onClick={() => onCite(+c[1])} className="mx-0.5 rounded bg-accent-soft px-1 align-[1px] text-[11px] font-medium text-accent hover:underline">{c[1]}</button>;
      if (/^`.+`$/.test(p)) return <code key={i} className="rounded bg-hover px-1 font-mono text-[12.5px]">{p.slice(1, -1)}</code>;
      return p.startsWith("**") ? <strong key={i}>{p.slice(2, -2)}</strong> : <Fragment key={i}>{p}</Fragment>;
    });
  return (
    <div className="space-y-1.5 text-[14px] leading-relaxed">
      {text.split(/\n+/).filter((l) => l.trim()).map((l, i) => {
        const b = /^\s*(?:[-*•]|\d+\.)\s+(.*)$/.exec(l);
        return b ? <div key={i} className="flex gap-2 pl-1"><span className="text-ink-3">•</span><span>{inline(b[1])}</span></div> : <p key={i}>{inline(l.replace(/^#+\s*/, ""))}</p>;
      })}
    </div>
  );
}
export function Sources({ items, open, setOpen }: { items: Citation[]; open: number | null; setOpen: (n: number | null) => void }) {
  const cur = items.find((c) => c.n === open);
  if (!items.length) return null;
  return (
    <div className="mt-4">
      <div className="mb-1.5 text-xs font-medium text-ink-2">Sources</div>
      <div className="flex flex-wrap gap-1.5">
        {items.map((c) => <button key={c.chunk_id} type="button" onClick={() => setOpen(c.n)} className={`max-w-full truncate rounded-md border px-2 py-1 text-xs transition-colors hover:border-accent ${c.cited ? "border-line-strong" : "border-line text-ink-3"}`}><span className="font-medium">{c.n}</span> {c.title}{c.heading && `, ${c.heading}`}{!c.cited && " (not cited)"}</button>)}
      </div>
      <Modal open={!!cur} onClose={() => setOpen(null)} title={cur ? `${cur.n}. ${cur.title}` : ""}>
        {cur && <><p className="text-xs text-ink-3">{cur.heading}{cur.page ? `, page ${cur.page}` : ""}. Relevance {cur.score.toFixed(2)}.</p><Code>{cur.content}</Code></>}
      </Modal>
    </div>
  );
}
export function Grounding({ g }: { g: { grounded_rate: number; citation_accuracy: number | null; claims: Claim[]; invalid_citations: number[] } }) {
  const [open, setOpen] = useState(false);
  const weak = g.claims.filter((c) => !c.grounded).length;
  return (
    <div className="mt-3">
      <button type="button" onClick={() => setOpen(!open)} className="flex flex-wrap items-center gap-2 text-xs">
        <Badge tone={g.grounded_rate >= 0.8 ? "good" : g.grounded_rate >= 0.5 ? "warn" : "bad"}>{pct(g.grounded_rate)} of claims found in sources</Badge>
        {g.citation_accuracy !== null && <Badge tone={g.citation_accuracy >= 0.8 ? "good" : "warn"}>{pct(g.citation_accuracy)} of citations correct</Badge>}
        {g.invalid_citations.length > 0 && <Badge tone="bad">Cites missing source {g.invalid_citations.join(", ")}</Badge>}
        <span className="text-ink-3">{open ? "Hide" : weak ? `Show ${weak} unsupported` : "Show checks"}</span>
      </button>
      {open && <ul className="mt-2 space-y-1 text-xs">{g.claims.map((c, i) => <li key={i} className="flex gap-2"><span className={`tnum w-10 shrink-0 ${c.grounded ? "text-good" : "text-bad"}`}>{pct(c.support)}</span><span className="text-ink-2">{c.text}</span></li>)}</ul>}
    </div>
  );
}
export function SqlArtifact({ id }: { id: string }) {
  const { value: q } = useGet<Query>(`/analytics/queries/${id}`);
  if (!q) return null;
  return (
    <div className="mt-4 rounded-xl border border-line p-4">
      {q.status === "completed" ? <ResultView columns={q.columns} rows={q.rows} chart={q.chart} extra={<Link className="text-xs text-accent hover:underline" to={`/analytics?q=${id}`}>Open with evidence</Link>} /> : <p className="text-bad">{q.error}</p>}
      <details className="mt-3 text-xs"><summary className="cursor-pointer text-ink-3">SQL that ran</summary><Code className="mt-2">{q.sql}</Code></details>
    </div>
  );
}
export function Artifacts({ items }: { items: Artifact[] }) {
  const g = items.find((a) => a.type === "grounding");
  const tools = items.filter((a) => a.type === "tool");
  return (
    <>
      {g && <Grounding g={g as any} />}
      {items.filter((a) => a.type === "sql_query").map((a) => <SqlArtifact key={a.query_id} id={a.query_id} />)}
      {items.filter((a) => a.type === "evaluation_run").map((a) => <p key={a.run_id} className="mt-3 text-xs"><Link className="text-accent hover:underline" to={`/evaluation?run=${a.run_id}`}>Open the evaluation behind this answer</Link></p>)}
      {tools.map((t, i) => <details key={i} className="mt-3 text-xs"><summary className="cursor-pointer text-ink-2"><span className="font-mono">{t.tool}</span> {t.ok ? "returned" : "failed"} in {ms(t.latency_ms)}</summary><Code className="mt-2">{`${JSON.stringify(t.arguments)}\n\n${t.result}`}</Code></details>)}
    </>
  );
}
