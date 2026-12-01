import { ArrowUp, Square, Star, Waypoints } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { Badge, Button, Empty, ErrorNote, Select, Status } from "@/components/ui";
import { Artifacts, Prose, Sources } from "@/features/Answer";
import { showError, useAction, useGet } from "@/hooks";
import { cn, ms, num, title, usd } from "@/lib/utils";
import { api, stream, type StreamEvent } from "@/services/api";
import type { Agent, Execution, Model } from "@/types";

const STARTERS: [string, string][] = [
  ["research-agent", "Find all documents related to the Atlas project and summarize the technical decisions."],
  ["business-analyst", "Compare revenue across the last four quarters and identify unusual changes."],
  ["project-assistant", "Retrieve the latest project status for Atlas from our internal project management system."],
  ["quality-analyst", "Did the latest prompt change reduce answer quality?"],
];
interface Turn { input: string; id?: string; text: string; events: StreamEvent[]; exec?: Execution; error?: Error; started: number; picked?: string }

export default function Playground() {
  const [params] = useSearchParams();
  const { value: agents } = useGet<Agent[]>("/agents?status=active&page_size=100");
  const { value: models } = useGet<Model[]>("/models");
  const [slug, setSlug] = useState(params.get("agent") ?? "auto");
  const [model, setModel] = useState("");
  const [text, setText] = useState("");
  const [turns, setTurns] = useState<Turn[]>([]);
  const [conv, setConv] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const abort = useRef<AbortController | null>(null);
  const end = useRef<HTMLDivElement>(null);
  const patch = (f: (t: Turn) => Turn) => setTurns((ts) => ts.map((t, i) => (i === ts.length - 1 ? f(t) : t)));
  useEffect(() => { end.current?.scrollIntoView({ block: "end", behavior: "smooth" }); }, [turns.length, turns.at(-1)?.exec?.id]);
  useEffect(() => { setConv(null); }, [slug]);
  useEffect(() => () => abort.current?.abort(), []);

  const send = async (input: string, target = slug) => {
    if (!input.trim() || busy) return;
    setText(""); setBusy(true);
    setTurns((t) => [...t, { input, text: "", events: [], started: Date.now() }]);
    const ctl = new AbortController();
    abort.current = ctl;
    try {
      let agent = target, cid = target === slug ? conv : null;
      if (agent === "auto") {
        const r = await api.post<any>("/agents/route", { input });
        if (!r.data.agent) throw new Error("No agent is a clear match for this request. Choose one above.");
        agent = r.data.agent;
        patch((t) => ({ ...t, picked: `${agents?.find((a) => a.slug === agent)?.name ?? agent}: ${r.data.reasons[0]}` }));
      } else if (!cid) {
        cid = (await api.post<any>("/conversations", { agent, title: input.slice(0, 100) })).data.id;
        if (target === slug) setConv(cid);
      }
      await stream("POST", `/agents/${agent}/execute/stream`, { input, conversation_id: cid, model: model || null }, async (e) => {
        patch((t) => ({
          ...t, id: e.execution_id ?? t.id, events: e.type === "token" || e.type === "ping" ? t.events : [...t.events, e],
          text: e.type === "token" ? t.text + e.text : e.type === "token_reset" ? "" : t.text,
        }));
      }, ctl.signal);
      let id = "";
      setTurns((ts) => { id = ts.at(-1)?.id ?? ""; return ts; });
      await new Promise((r) => setTimeout(r, 30));
      if (id) { const x = (await api.get<Execution>(`/executions/${id}`)).data; patch((t) => ({ ...t, exec: x })); }
    } catch (e) {
      if (!ctl.signal.aborted) patch((t) => ({ ...t, error: e as Error }));
    } finally { setBusy(false); abort.current = null; }
  };
  const stop = async () => {
    const id = turns.at(-1)?.id;
    if (id) await api.post(`/executions/${id}/cancel`).catch(showError);
  };
  const starters = STARTERS.filter(([s]) => agents?.some((a) => a.slug === s));
  return (
    <div className="mx-auto flex h-[calc(100dvh-48px)] max-w-[860px] flex-col px-4 sm:px-8 lg:h-dvh">
      <header className="flex flex-wrap items-center gap-2 py-4">
        <h1 className="mr-auto text-[22px] font-semibold">Playground</h1>
        <Select aria-label="Agent" className="w-52" value={slug} onChange={(e) => setSlug(e.target.value)}><option value="auto">Choose an agent for me</option>{agents?.map((a) => <option key={a.id} value={a.slug}>{a.name}</option>)}</Select>
        <Select aria-label="Model" className="w-48" value={model} onChange={(e) => setModel(e.target.value)}><option value="">Agent's own model</option>{models?.filter((m) => m.capabilities.includes("chat") && m.enabled).map((m) => <option key={m.id} value={m.name} disabled={!m.configured}>{m.display_name}{m.configured ? "" : " (not configured)"}</option>)}</Select>
        {turns.length > 0 && <Button onClick={() => { setTurns([]); setConv(null); }} disabled={busy}>Clear</Button>}
      </header>
      <div className="min-h-0 flex-1 overflow-y-auto pb-6">
        {!turns.length && (
          <div className="flex h-full flex-col items-center justify-center">
            <p className="mb-4 text-ink-2">Ask a question, or start with one of these.</p>
            <div className="grid w-full gap-2 sm:grid-cols-2">{starters.map(([s, q]) => <button key={s} type="button" onClick={() => { setSlug(s); send(q, s); }} className="flex flex-col justify-start rounded-xl border border-line bg-panel p-4 text-left transition-colors hover:border-accent"><div className="text-xs text-ink-3">{agents!.find((a) => a.slug === s)!.name}</div><div className="mt-1">{q}</div></button>)}</div>
            {agents && !starters.length && <Empty>Create an agent first, then come back to try it.</Empty>}
          </div>
        )}
        <div className="space-y-8">{turns.map((t, i) => <TurnView key={i} t={t} live={busy && i === turns.length - 1} onChange={(x) => setTurns((ts) => ts.map((y, k) => (k === i ? { ...y, exec: x } : y)))} />)}</div>
        <div ref={end} />
      </div>
      <form onSubmit={(e) => { e.preventDefault(); send(text); }} className="mb-5 flex items-end gap-2 rounded-2xl border border-line-strong bg-panel p-2 pl-4 focus-within:border-accent focus-within:ring-3 focus-within:ring-accent-soft">
        <textarea aria-label="Message" rows={1} value={text} placeholder="Ask something" onChange={(e) => setText(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(text); } }} className="field-sizing-content max-h-40 min-h-8 flex-1 resize-none bg-transparent py-1.5 text-[14px] placeholder:text-ink-3 focus:outline-none" />
        {busy ? <Button variant="secondary" size="icon" aria-label="Stop" onClick={stop}><Square className="size-3.5 fill-current" /></Button> : <Button type="submit" variant="primary" size="icon" aria-label="Send" disabled={!text.trim()}><ArrowUp className="size-4" /></Button>}
      </form>
    </div>
  );
}

const label = (e: StreamEvent): string | null => {
  switch (e.type) {
    case "accepted": return "Queued";
    case "started": return "Started";
    case "routed": return e.routing.tools?.length ? `Routed to ${e.routing.tools.join(", ")}` : e.routing.use_retrieval ? "Routed to retrieval" : "Answering directly";
    case "memory": return `Recalled ${e.count} memories`;
    case "retrieved": return e.count ? `Found ${e.count} passages in ${new Set(e.sources).size} documents${e.degraded?.length ? ` (${e.degraded.join("; ")})` : ""}` : "Found no passages";
    case "guardrail": return `Guardrail flagged: ${e.flags.map(title).join(", ")}`;
    case "tool_start": return `Calling ${e.tool}`;
    case "tool_end": return `${e.tool} ${e.ok ? "returned" : `failed (${e.error})`} in ${ms(e.latency_ms)}`;
    case "waiting_approval": return "Waiting for a person to approve";
    default: return null;
  }
};
function TurnView({ t, live, onChange }: { t: Turn; live: boolean; onChange: (x: Execution) => void }) {
  const [cite, setCite] = useState<number | null>(null);
  const [, tick] = useState(0);
  useEffect(() => { if (!live) return; const h = setInterval(() => tick((n) => n + 1), 1000); return () => clearInterval(h); }, [live]);
  const steps = t.events.map(label).filter(Boolean) as string[];
  const x = t.exec;
  const body = x?.output ?? t.text;
  return (
    <article className="animate-rise">
      <div className="mb-3 ml-auto w-fit max-w-[85%] rounded-2xl rounded-br-md bg-ink/8 px-4 py-2.5 text-[14px]">{t.input}</div>
      {t.picked && <p className="mb-1 text-xs text-ink-3">{t.picked}</p>}
      <details open={live && !t.text} className="mb-2 text-xs text-ink-3"><summary className="cursor-pointer select-none">{live ? <span className="inline-flex items-center gap-1.5"><span className="animate-dot size-1.5 rounded-full bg-accent" />{steps.at(-1) ?? "Sending"}, {Math.round((Date.now() - t.started) / 1000)}s</span> : `${steps.length} steps`}</summary><ol className="mt-1.5 space-y-0.5 border-l border-line pl-3">{steps.map((s, i) => <li key={i}>{s}</li>)}</ol></details>
      {t.error && <ErrorNote error={t.error} />}
      {x?.status === "failed" && <ErrorNote error={new Error(x.error ?? "Failed")} />}
      {x?.status === "waiting_approval" && <p className="rounded-xl bg-warn-soft px-4 py-3 text-warn">This action needs approval. <Link to="/approvals" className="underline">Review it</Link>, then refresh here. <button type="button" className="underline" onClick={async () => onChange((await api.get<Execution>(`/executions/${x.id}`)).data)}>Refresh</button></p>}
      {body && <Prose text={body} onCite={x?.citations.length ? setCite : undefined} />}
      {x && <><Sources items={x.citations} open={cite} setOpen={setCite} /><Artifacts items={x.artifacts} /><Footer x={x} /></>}
    </article>
  );
}
function Footer({ x }: { x: Execution }) {
  const [rated, setRated] = useState(0);
  const rate = useAction((rating: number) => api.post(`/executions/${x.id}/feedback`, { rating }), { onSuccess: (_, r) => setRated(r) });
  return (
    <footer className="tnum mt-4 flex flex-wrap items-center gap-x-4 gap-y-1 border-t border-line pt-2 text-xs text-ink-3">
      {x.status !== "completed" && <Status value={x.status} />}
      <span>{x.model_name}</span>{x.routing.provider === "test_engine" && <Badge tone="warn">Rule-based test engine, not a language model</Badge>}{x.routing.fallback_from && <Badge tone="warn">Fell back from {x.routing.fallback_from}</Badge>}
      <span>{ms(x.latency_ms)}</span><span>first token {ms(x.ttft_ms)}</span><span>{num(x.input_tokens)} in, {num(x.output_tokens)} out</span><span>{usd(x.cost_usd)}</span>
      {x.trace_id && <Link to={`/traces/${x.trace_id}`} className="inline-flex items-center gap-1 text-accent hover:underline"><Waypoints className="size-3" />Trace</Link>}
      <span className="ml-auto flex" role="group" aria-label="Rate this answer">{[1, 2, 3, 4, 5].map((n) => <button key={n} type="button" aria-label={`${n} of 5`} onClick={() => rate.mutate(n)} className="p-0.5"><Star className={cn("size-3.5", n <= rated ? "fill-warn text-warn" : "text-ink-3")} /></button>)}</span>
    </footer>
  );
}
