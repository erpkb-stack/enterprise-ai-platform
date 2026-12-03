import { FileUp, Globe, Lock, Plus, RotateCw, Search, Trash2 } from "lucide-react";
import { useRef, useState } from "react";
import { Badge, Button, Code, Empty, ErrorNote, Field, Input, Loading, Modal, Page, Pager, Panel, Section, Select, Status, Table, Toggle } from "@/components/ui";
import { AccessModal } from "@/features/Access";
import { Grounding, Prose, Sources } from "@/features/Answer";
import { showError, useAction, useCan, useGet, useRefresh } from "@/hooks";
import { ago, bytes, ms, num } from "@/lib/utils";
import { api } from "@/services/api";
import type { Doc, Kb } from "@/types";

export default function Knowledge() {
  const can = useCan();
  const write = can("knowledge.write");
  const refresh = useRefresh();
  const { value: kbs } = useGet<Kb[]>("/knowledge-bases");
  const [pick, setPick] = useState("");
  const kb = kbs?.find((k) => k.id === pick) ?? kbs?.[0];
  const [page, setPage] = useState(1);
  const { value: docs, meta } = useGet<Doc[]>(kb ? `/knowledge-bases/${kb.id}/documents?page=${page}` : null, { refetchInterval: (q) => (q.state.data?.data.some((d) => ["queued", "processing"].includes(d.status)) ? 2000 : false) });
  const [doc, setDoc] = useState<string | null>(null);
  const { value: detail } = useGet<any>(doc ? `/documents/${doc}/chunks` : null);
  const [share, setShare] = useState<{ path: string; name: string } | null>(null);
  const [priv, setPriv] = useState(false);
  const [web, setWeb] = useState<string | null>(null);
  const [make, setMake] = useState<{ name: string; description: string; visibility: string } | null>(null);
  const [q, setQ] = useState("");
  const [cite, setCite] = useState<number | null>(null);
  const [drag, setDrag] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  const R = ["/knowledge-bases", "/documents"];
  const ask = useAction((query: string) => api.post<any>("/retrieval/answer", { query, knowledge_bases: kb ? [kb.id] : [] }));
  const search = useAction((query: string) => api.post<any>("/retrieval/search", { query, knowledge_bases: kb ? [kb.id] : [] }));
  const create = useAction(() => api.post<Kb>("/knowledge-bases", make), { refresh: R, done: "Knowledge base created", onSuccess: (k) => { setMake(null); setPick(k.id); } });
  const addWeb = useAction(() => api.post(`/knowledge-bases/${kb!.id}/web`, { url: web, visibility: priv ? "restricted" : "inherit" }), { refresh: R, done: "Page queued for ingestion", onSuccess: () => setWeb(null) });
  const del = useAction((id: string) => api.del(`/documents/${id}`), { refresh: R, done: "Document deleted" });
  const redo = useAction((id: string) => api.post(`/documents/${id}/reingest`), { refresh: R });
  const upload = async (files: FileList | null) => { for (const f of files ?? []) { try { await api.upload(`/knowledge-bases/${kb!.id}/documents`, f, { visibility: priv ? "restricted" : "inherit" }); } catch (e) { showError(e); } } refresh(...R); };
  if (!kbs) return <Loading />;
  const a = ask.data?.data, s = search.data?.data;
  return (
    <Page title="Knowledge" lede="Documents are parsed, split, embedded and indexed. Passages that look like instructions are withheld from models." actions={<>{kbs.length > 0 && <Select aria-label="Knowledge base" className="w-56" value={kb?.id} onChange={(e) => { setPick(e.target.value); setPage(1); }}>{kbs.map((k) => <option key={k.id} value={k.id}>{k.name}{k.visibility === "restricted" ? " (restricted)" : ""}</option>)}</Select>}{write && <Button onClick={() => setMake({ name: "", description: "", visibility: "organization" })}><Plus className="size-4" />New base</Button>}</>}>
      {!kb ? <Panel><Empty>Create a knowledge base to start adding documents.</Empty></Panel> : (
        <div className="grid gap-4 xl:grid-cols-[1.65fr_1fr]">
          <Section title={kb.name} note={`${num(kb.documents)} documents, ${num(kb.chunks)} passages, ${bytes(kb.bytes)}`} flush actions={write && <>{kb.can_share && <Button size="sm" onClick={() => setShare({ path: `/knowledge-bases/${kb.id}`, name: kb.name })}><Lock className="size-3.5" />Access</Button>}<Button size="sm" onClick={() => setWeb("")}><Globe className="size-3.5" />Web page</Button><Button size="sm" variant="primary" onClick={() => input.current?.click()}><FileUp className="size-3.5" />Upload</Button><input ref={input} type="file" multiple hidden accept=".pdf,.docx,.csv,.xlsx,.json,.txt,.md,.html,.log" onChange={(e) => { upload(e.target.files); e.target.value = ""; }} /></>}>
            {write && <div className="border-b border-line px-5 pb-2"><Toggle label="Keep new documents private" hint="Only you can read them until you share them." checked={priv} onChange={setPriv} /></div>}
            <div onDragOver={(e) => { e.preventDefault(); if (write) setDrag(true); }} onDragLeave={() => setDrag(false)} onDrop={(e) => { e.preventDefault(); setDrag(false); if (write) upload(e.dataTransfer.files); }} className={drag ? "bg-accent-soft" : ""}>
              <Table rows={docs} keyOf={(d) => d.id} onRow={(d) => (d.readable ? setDoc(d.id) : d.can_share && setShare({ path: `/documents/${d.id}`, name: d.title }))} empty={write ? "Drop files here: PDF, Word, Excel, CSV, JSON, HTML or text." : "No documents yet."} cols={[
                { head: "Document", cell: (d) => <div><span className="font-medium">{d.title}</span> {d.visibility === "restricted" && <Badge tone="accent"><Lock className="size-3" />{d.readable ? "Restricted" : "You cannot read this"}</Badge>}{d.error && <div className="text-xs text-bad">{d.error}</div>}{d.meta.flagged_chunks > 0 && <div><Badge tone="bad">{d.meta.flagged_chunks} passage withheld</Badge></div>}</div> }, { head: "Status", cell: (d) => <Status value={d.status} /> }, { head: "Passages", right: true, cell: (d) => num(d.chunk_count) }, { head: "Size", right: true, cell: (d) => bytes(d.size_bytes) }, { head: "Added", right: true, cell: (d) => ago(d.created_at) },
                { head: "", right: true, cell: (d) => write && <span className="flex justify-end">{d.can_share && <Button variant="ghost" size="icon" aria-label={`Who can read ${d.title}`} onClick={(e) => { e.stopPropagation(); setShare({ path: `/documents/${d.id}`, name: d.title }); }}><Lock className="size-3.5" /></Button>}<Button variant="ghost" size="icon" aria-label="Ingest again" onClick={(e) => { e.stopPropagation(); redo.mutate(d.id); }}><RotateCw className="size-3.5" /></Button><Button variant="danger" size="icon" aria-label={`Delete ${d.title}`} onClick={(e) => { e.stopPropagation(); del.mutate(d.id); }}><Trash2 className="size-3.5" /></Button></span> }]} />
              <Pager meta={meta} page={page} onPage={setPage} />
            </div>
          </Section>
          <Section title="Ask this knowledge base">
            <form onSubmit={(e) => { e.preventDefault(); ask.mutate(q); search.reset(); }} className="flex gap-2"><Input aria-label="Question" value={q} placeholder="How often do secrets rotate?" onChange={(e) => setQ(e.target.value)} /><Button aria-label="Search passages only" size="icon" className="h-8.5 w-9 shrink-0" disabled={!q} onClick={() => { search.mutate(q); ask.reset(); }}><Search className="size-4" /></Button><Button type="submit" variant="primary" disabled={!q} busy={ask.isPending}>Ask</Button></form>
            {ask.isPending && <Loading label="Retrieving, then writing the answer" />}{ask.error && <div className="mt-3"><ErrorNote error={ask.error} /></div>}
            {a && <div className="mt-4"><Prose text={a.answer} onCite={setCite} />{a.grounding && <Grounding g={a.grounding} />}<Sources items={a.citations} open={cite} setOpen={setCite} /><p className="tnum mt-3 text-xs text-ink-3">{a.model} in {ms(a.latency_ms)}. Retrieval took {ms(a.retrieval.latency_ms)}.{a.retrieval.degraded.length > 0 && ` ${a.retrieval.degraded.join(". ")}.`}</p></div>}
            {s && <div className="mt-4 space-y-3"><p className="tnum text-xs text-ink-3">{s.hits.length} passages in {ms(s.latency_ms)}.{s.degraded.length > 0 && ` ${s.degraded.join(". ")}.`}</p>{s.hits.map((h: any) => <div key={h.chunk_id} className="border-t border-line pt-2"><div className="flex items-baseline justify-between gap-2"><span className="font-medium">{h.title}{h.heading && <span className="font-normal text-ink-3">, {h.heading}</span>}</span><span className="tnum text-xs text-ink-3">{h.score.toFixed(2)}</span></div><p className="text-ink-2">{h.context}</p><p className="tnum text-xs text-ink-3">{h.ranks.keyword && `keyword #${h.ranks.keyword.rank} `}{h.ranks.semantic && `semantic #${h.ranks.semantic.rank} `}rerank {h.ranks.rerank}</p></div>)}</div>}
          </Section>
        </div>
      )}
      <Modal wide open={!!doc} onClose={() => setDoc(null)} title={detail?.document.title ?? "Document"}>{!detail ? <Loading /> : <><p className="text-xs text-ink-3">{Object.entries(detail.document.meta).filter(([, v]) => typeof v !== "object").map(([k, v]) => `${k}: ${v}`).join(", ")}</p>{detail.chunks.map((c: any) => <div key={c.id}><div className="mb-1 flex gap-2 text-xs text-ink-3"><span>{c.ordinal + 1}</span><span>{c.heading}</span><span>{c.token_count} tokens</span>{c.meta.injection && <Badge tone="bad">Withheld: {c.meta.injection.join(", ")}</Badge>}</div><Code>{c.content}</Code></div>)}</>}</Modal>
      <Modal open={web !== null} onClose={() => setWeb(null)} title="Add a web page" footer={<Button variant="primary" busy={addWeb.isPending} disabled={!web} onClick={() => addWeb.mutate()}>Add page</Button>}><Field label="URL" hint="The host must be listed as an authorized web source in Settings."><Input value={web ?? ""} placeholder="https://…" onChange={(e) => setWeb(e.target.value)} /></Field></Modal>
      <Modal open={!!make} onClose={() => setMake(null)} title="New knowledge base" footer={<Button variant="primary" busy={create.isPending} disabled={(make?.name ?? "").length < 2} onClick={() => create.mutate()}>Create</Button>}>{make && <><Field label="Name"><Input value={make.name} onChange={(e) => setMake({ ...make, name: e.target.value })} /></Field><Field label="Description"><Input value={make.description} onChange={(e) => setMake({ ...make, description: e.target.value })} /></Field><Toggle label="Limit to chosen people" hint="Only you can open it until you share it." checked={make.visibility === "restricted"} onChange={(v) => setMake({ ...make, visibility: v ? "restricted" : "organization" })} /></>}</Modal>
      <AccessModal path={share?.path ?? null} name={share?.name ?? ""} onClose={() => setShare(null)} />
    </Page>
  );
}
