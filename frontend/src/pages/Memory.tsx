import { History, Pencil, Plus, Trash2 } from "lucide-react";
import { useState } from "react";
import { Badge, Button, Code, Field, Input, Loading, Meter, Modal, Page, Pager, Section, Select, Table, Textarea } from "@/components/ui";
import { useAction, useCan, useGet } from "@/hooks";
import { ago, num, title, when } from "@/lib/utils";
import { api } from "@/services/api";
import type { Mem } from "@/types";

const ABOUT: Record<string, string> = { working: "Scratch notes for one task. Gone within the hour.", conversation: "Facts from one conversation.", episodic: "What happened in past runs.", semantic: "Things known about you.", long_term: "Kept until you delete it.", shared: "Organizational facts everyone can read." };
export default function Memory() {
  const can = useCan();
  const [type, setType] = useState("");
  const [page, setPage] = useState(1);
  const [q, setQ] = useState("");
  const { value: counts } = useGet<Record<string, number>>("/memory/counts");
  const { value: rows, meta } = useGet<Mem[]>(`/memory?type=${type}&page=${page}`);
  const [draft, setDraft] = useState<any>(null);
  const [hist, setHist] = useState<string | null>(null);
  const { value: versions } = useGet<Mem[]>(hist ? `/memory/${hist}/history` : null);
  const R = ["/memory"];
  const find = useAction(() => api.post<Mem[]>("/memory/search", { query: q, types: type ? [type] : null, limit: 12 }));
  const save = useAction(() => (draft.id ? api.put(`/memory/${draft.id}`, { content: draft.content }) : api.post("/memory", { type: draft.type, content: draft.content, importance: draft.importance })), { refresh: R, done: draft?.id ? "Saved as a new version" : "Remembered", onSuccess: () => setDraft(null) });
  const del = useAction((id: string) => api.del(`/memory/${id}`), { refresh: R, done: "Deleted, including every version" });
  const results = find.data?.data;
  if (!counts) return <Loading />;
  return (
    <Page title="Memory" lede="Personal memory is visible only to its owner, administrators included. Shared knowledge is kept apart from it." actions={can("memory.write") && <Button variant="primary" onClick={() => setDraft({ type: type || "semantic", content: "", importance: 0.5 })}><Plus className="size-4" />Add memory</Button>}>
      <div className="mb-4 grid grid-cols-2 gap-2 md:grid-cols-3 xl:grid-cols-6">{Object.entries(counts).map(([t, n]) => <button type="button" key={t} aria-pressed={type === t} onClick={() => { setType(type === t ? "" : t); setPage(1); find.reset(); }} className={`flex flex-col justify-start rounded-xl border bg-panel p-4 text-left transition-colors ${type === t ? "border-accent" : "border-line hover:border-line-strong"}`}><div className="flex items-baseline justify-between"><span className="font-medium">{title(t)}</span><span className="tnum text-lg font-semibold">{num(n)}</span></div><p className="mt-1 text-xs leading-4 text-ink-3">{ABOUT[t]}</p></button>)}</div>
      <Section title={results ? "Recall results" : type ? title(type) : "All memory you can see"} flush actions={<form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); q ? find.mutate() : find.reset(); }}><Input aria-label="Recall" className="w-64" placeholder="Recall by meaning" value={q} onChange={(e) => { setQ(e.target.value); if (!e.target.value) find.reset(); }} /><Button type="submit" busy={find.isPending}>Recall</Button></form>}>
        <Table rows={results ?? rows} keyOf={(m) => m.id} empty={results ? "Nothing relevant enough was found." : "No memories here."} cols={[
          { head: "Content", cell: (m) => <span className="line-clamp-2 max-w-[70ch]">{m.content}</span> }, { head: "Type", cell: (m) => <Badge tone={m.type === "shared" ? "accent" : "plain"}>{title(m.type)}</Badge> },
          ...(results ? [{ head: "Relevance", cell: (m: Mem) => <div className="w-36" title={`similarity ${m.similarity}, recency ${m.recency}, importance ${m.importance}`}><Meter value={m.score!} label={m.score!.toFixed(2)} /></div> }] : [{ head: "Importance", right: true, cell: (m: Mem) => num(m.importance, 2) }, { head: "Recalled", right: true, cell: (m: Mem) => num(m.access_count) }]),
          { head: "Source", cell: (m) => <span className="text-xs text-ink-3">{title(m.provenance.source ?? "unknown")}, v{m.version}</span> }, { head: "Expires", right: true, cell: (m) => (m.expires_at ? when(m.expires_at) : "Never") }, { head: "Added", right: true, cell: (m) => ago(m.created_at) },
          { head: "", right: true, cell: (m) => <span className="flex justify-end"><Button variant="ghost" size="icon" aria-label="History" onClick={() => setHist(m.id)}><History className="size-3.5" /></Button>{can("memory.write") && <><Button variant="ghost" size="icon" aria-label="Edit" onClick={() => setDraft({ ...m })}><Pencil className="size-3.5" /></Button><Button variant="danger" size="icon" aria-label="Delete" onClick={() => del.mutate(m.id)}><Trash2 className="size-3.5" /></Button></>}</span> }]} />
        {!results && <Pager meta={meta} page={page} onPage={setPage} />}
      </Section>
      <Modal open={!!draft} onClose={() => setDraft(null)} title={draft?.id ? "Edit memory" : "Add memory"} footer={<Button variant="primary" busy={save.isPending} disabled={!draft?.content.trim()} onClick={() => save.mutate()}>Save</Button>}>{draft && <>{!draft.id && <div className="grid grid-cols-2 gap-3"><Field label="Type"><Select value={draft.type} onChange={(e) => setDraft({ ...draft, type: e.target.value })}>{Object.keys(ABOUT).filter((t) => t !== "shared" || can("memory.share")).map((t) => <option key={t} value={t}>{title(t)}</option>)}</Select></Field><Field label="Importance (0 to 1)"><Input type="number" step="0.1" min="0" max="1" value={draft.importance} onChange={(e) => setDraft({ ...draft, importance: +e.target.value })} /></Field></div>}<Field label="Content"><Textarea rows={5} value={draft.content} onChange={(e) => setDraft({ ...draft, content: e.target.value })} /></Field></>}</Modal>
      <Modal open={!!hist} onClose={() => setHist(null)} title="Version history">{versions?.map((v) => <div key={v.id}><div className="mb-1 text-xs text-ink-3">Version {v.version}, {when(v.created_at)}</div><Code>{v.content}</Code></div>) ?? <Loading />}</Modal>
    </Page>
  );
}
