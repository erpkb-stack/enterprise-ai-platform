import { useEffect, useState } from "react";
import { Button, Empty, Field, Input, Loading, Page, Panel, Section, Select, Toggle } from "@/components/ui";
import { useAction, useCan, useGet } from "@/hooks";
import { ms, num, title } from "@/lib/utils";
import { api } from "@/services/api";
import type { Kb, Model } from "@/types";

export default function Pipeline() {
  const can = useCan();
  const { value: kbs } = useGet<Kb[]>("/knowledge-bases");
  const { value: opts } = useGet<any>("/retrieval/options");
  const { value: models } = useGet<Model[]>("/models");
  const [pick, setPick] = useState("");
  const kb = kbs?.find((k) => k.id === pick) ?? kbs?.[0];
  const [p, setP] = useState<any>(null);
  const [q, setQ] = useState("who may see contact detail columns");
  useEffect(() => { if (kb) setP({ ...kb.pipeline_effective }); }, [kb?.id, JSON.stringify(kb?.pipeline)]); // eslint-disable-line
  const save = useAction(() => api.put<any>(`/knowledge-bases/${kb!.id}`, { name: kb!.name, description: kb!.description, pipeline: Object.fromEntries(Object.entries(p).filter(([k, v]) => JSON.stringify(v) !== JSON.stringify(opts.defaults[k]))) }), { refresh: ["/knowledge-bases"], done: (r) => (r.reindexing ? "Saved. Documents are being indexed again." : "Saved") });
  const run = useAction((o: any) => api.post<any>("/retrieval/search", { query: q, knowledge_bases: [kb!.id], overrides: o }));
  if (!kbs || !opts) return <Loading />;
  if (!kb || !p) return <Page title="RAG pipeline"><Panel><Empty>Create a knowledge base first.</Empty></Panel></Page>;
  const set = (k: string, v: any) => setP({ ...p, [k]: v });
  const N = (k: string, l: string, step = 1, hint?: string) => <Field label={l} hint={hint}><Input type="number" step={step} value={p[k]} onChange={(e) => set(k, +e.target.value)} /></Field>;
  const dirty = JSON.stringify(p) !== JSON.stringify(kb.pipeline_effective);
  const reindex = ["chunk_strategy", "chunk_size", "chunk_overlap", "embedding_model"].some((k) => p[k] !== kb.pipeline_effective[k]);
  const r = run.data?.data;
  const queryTime = Object.fromEntries(Object.entries(p).filter(([k]) => !["chunk_strategy", "chunk_size", "chunk_overlap"].includes(k)));
  return (
    <Page title="RAG pipeline" lede="Each stage is configurable per knowledge base. Try a change on a real question before saving it." actions={<><Select aria-label="Knowledge base" className="w-56" value={kb.id} onChange={(e) => setPick(e.target.value)}>{kbs.map((k) => <option key={k.id} value={k.id}>{k.name}</option>)}</Select>{can("knowledge.write") && <Button variant="primary" disabled={!dirty} busy={save.isPending} onClick={() => save.mutate()}>{reindex ? "Save and index again" : "Save"}</Button>}</>}>
      <div className="grid gap-4 xl:grid-cols-[1fr_1fr]">
        <div className="space-y-4">
          <Section title="Split and embed" note="Changing these re-indexes every document."><div className="grid grid-cols-2 gap-3"><Field label="Chunking" hint={{ structure: "Never crosses a heading", sentence: "Whole sentences", fixed: "Sliding token window" }[p.chunk_strategy as string]}><Select value={p.chunk_strategy} onChange={(e) => set("chunk_strategy", e.target.value)}>{opts.chunk_strategies.map((c: string) => <option key={c} value={c}>{title(c)}</option>)}</Select></Field><Field label="Embedding model"><Select value={p.embedding_model} onChange={(e) => set("embedding_model", e.target.value)}><option value="">Platform default</option>{models?.filter((m) => m.capabilities.includes("embed")).map((m) => <option key={m.id} value={m.name}>{m.display_name}</option>)}</Select></Field>{N("chunk_size", "Tokens per passage")}{N("chunk_overlap", "Overlap tokens")}</div></Section>
          <Section title="Search"><div className="grid grid-cols-2 gap-3"><Field label="Mode"><Select value={p.mode} onChange={(e) => set("mode", e.target.value)}>{opts.modes.map((c: string) => <option key={c} value={c}>{title(c)}</option>)}</Select></Field>{N("candidates", "Candidates")}{N("keyword_weight", "Keyword weight", 0.1)}{N("vector_weight", "Vector weight", 0.1)}{N("rrf_k", "Rank fusion constant")}</div><Toggle label="Expand the query with synonyms" checked={p.query_expansion} onChange={(v) => set("query_expansion", v)} /><Toggle label="Ask a model for alternative phrasings" hint="One extra model call per search" checked={p.multi_query} onChange={(v) => set("multi_query", v)} /></Section>
          <Section title="Rerank, compress, select"><div className="grid grid-cols-2 gap-3"><Field label="Reranker"><Select value={p.reranker} onChange={(e) => set("reranker", e.target.value)}>{opts.rerankers.map((c: any) => <option key={c.name} value={c.name} disabled={!c.available}>{title(c.name)}{c.available ? "" : " (not installed)"}</option>)}</Select></Field>{N("rerank_weight", "Reranker weight", 0.1)}{N("top_k", "Passages returned")}{N("max_per_document", "Most per document")}{N("min_relative_score", "Drop below this share of the best", 0.05)}{N("context_tokens", "Context token budget")}</div><Toggle label="Compress passages to relevant sentences" checked={p.compress} onChange={(v) => set("compress", v)} /><Toggle label="Withhold passages with embedded instructions" checked={p.exclude_flagged} onChange={(v) => set("exclude_flagged", v)} /></Section>
        </div>
        <Section title="Try it" note="Uses the settings on the left without saving them." className="self-start xl:sticky xl:top-4">
          <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); run.mutate(queryTime); }}><Input aria-label="Test question" value={q} onChange={(e) => setQ(e.target.value)} /><Button type="submit" variant="primary" busy={run.isPending}>Search</Button></form>
          {r && <div className="mt-4">
            <p className="tnum text-xs text-ink-3">{ms(r.latency_ms)} total. {Object.entries(r.timings).map(([k, v]) => `${title(k)} ${ms(v)}`).join(", ")}.</p>{r.queries[0] !== r.query && <p className="text-xs text-ink-3">Searched as: {r.queries.join(" | ")}</p>}{r.degraded.map((d: string) => <p key={d} className="text-xs text-warn">{d}</p>)}
            <ol className="mt-3 space-y-3">{r.hits.map((h: any) => <li key={h.chunk_id} className="border-t border-line pt-2"><div className="flex justify-between gap-3"><span className="font-medium">{h.n}. {h.title}<span className="font-normal text-ink-3">{h.heading && `, ${h.heading}`}</span></span><span className="tnum">{h.score.toFixed(3)}</span></div><p className="line-clamp-3 text-ink-2">{h.context}</p><p className="tnum text-xs text-ink-3">Keyword {h.ranks.keyword ? `#${h.ranks.keyword.rank}` : "–"}, semantic {h.ranks.semantic ? `#${h.ranks.semantic.rank} (${num(h.ranks.semantic.score, 2)})` : "–"}, rerank {num(h.ranks.rerank, 2)}</p></li>)}</ol>{!r.hits.length && <Empty>No passage matched.</Empty>}
          </div>}
        </Section>
      </div>
    </Page>
  );
}
