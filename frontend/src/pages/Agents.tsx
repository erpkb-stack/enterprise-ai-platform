import { Plus } from "lucide-react";
import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { Badge, Button, Empty, ErrorNote, Field, Input, Loading, Modal, Page, Panel, Select, Textarea } from "@/components/ui";
import { useAction, useCan, useGet } from "@/hooks";
import { ago, ms, num, pct, title } from "@/lib/utils";
import { api } from "@/services/api";
import type { Agent, Model } from "@/types";

export default function Agents() {
  const [q, setQ] = useState("");
  const [status, setStatus] = useState("active");
  const [open, setOpen] = useState(false);
  const [f, setF] = useState({ name: "", description: "", domain: "general", instructions: "", model: "auto" });
  const can = useCan();
  const nav = useNavigate();
  const { value: agents, error, refetch, isLoading } = useGet<Agent[]>(`/agents?status=${status}&q=${encodeURIComponent(q)}&page_size=100`);
  const { value: models } = useGet<Model[]>("/models");
  const create = useAction(() => api.post<Agent>("/agents", { name: f.name, description: f.description, domain: f.domain, config: { instructions: f.instructions, model_settings: { model: f.model } } }), { refresh: ["/agents"], done: "Agent created", onSuccess: (a) => nav(`/agents/${a.slug}`) });
  const up = (k: keyof typeof f) => ({ value: f[k], onChange: (e: any) => setF({ ...f, [k]: e.target.value }) });
  return (
    <Page title="Agents" lede="Each agent is a versioned configuration: instructions, model, tools, memory, retrieval and limits."
      actions={<><Input aria-label="Search agents" placeholder="Search" className="w-48" value={q} onChange={(e) => setQ(e.target.value)} /><Select aria-label="Status" className="w-32" value={status} onChange={(e) => setStatus(e.target.value)}><option value="active">Active</option><option value="archived">Archived</option></Select>{can("agents.write") && <Button variant="primary" onClick={() => setOpen(true)}><Plus className="size-4" />New agent</Button>}</>}>
      {error ? <ErrorNote error={error} retry={refetch} /> : isLoading ? <Loading /> : !agents?.length ? <Panel><Empty>{q ? "No agent matches that search." : "No agents here yet."}</Empty></Panel> : (
        <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
          {agents.map((a) => (
            <Link key={a.id} to={`/agents/${a.slug}`} className="flex flex-col rounded-xl border border-line bg-panel p-5 shadow-(--shadow) transition-colors hover:border-accent">
              <div className="flex items-start justify-between gap-3"><h2 className="text-base font-semibold">{a.name}</h2><Badge>{title(a.domain)}</Badge></div>
              <p className="mt-1 line-clamp-2 text-ink-2">{a.description || "No description."}</p>
              <div className="mt-3 flex flex-wrap gap-1.5">{[...a.mcp_servers.map((m) => `mcp: ${m}`), ...a.tools].slice(0, 4).map((t) => <Badge key={t}><span className="font-mono text-[11px]">{t}</span></Badge>)}{!a.tools.length && !a.mcp_servers.length && <span className="text-xs text-ink-3">No tools</span>}</div>
              <div className="mt-auto pt-4" /><dl className="tnum grid grid-cols-3 gap-2 border-t border-line pt-3 text-xs [&_dt]:text-ink-3">
                <div><dt>Runs</dt><dd>{num(a.stats?.executions ?? 0)}</dd></div><div><dt>Success</dt><dd>{pct(a.stats?.success_rate)}</dd></div><div><dt>Median</dt><dd>{ms(a.stats?.p50_ms)}</dd></div>
              </dl>
              <div className="mt-2 truncate text-xs text-ink-3">v{a.current_version} on {a.model}. {a.deployments.production ? `Production v${a.deployments.production}.` : "Not in production."} {a.stats ? `Last run ${ago(a.stats.last_run)}.` : "Not run yet."}</div>
            </Link>
          ))}
        </div>
      )}
      <Modal open={open} onClose={() => setOpen(false)} title="New agent" footer={<><Button onClick={() => setOpen(false)}>Cancel</Button><Button variant="primary" busy={create.isPending} disabled={f.name.length < 2 || !f.instructions} onClick={() => create.mutate()}>Create agent</Button></>}>
        <Field label="Name"><Input {...up("name")} /></Field>
        <Field label="What it does" hint="The router reads this to decide which agent should take a task."><Input {...up("description")} /></Field>
        <div className="grid grid-cols-2 gap-3"><Field label="Domain"><Input {...up("domain")} /></Field><Field label="Model"><Select {...up("model")}><option value="auto">Automatic routing</option>{models?.filter((m) => m.capabilities.includes("chat") && m.enabled).map((m) => <option key={m.id} value={m.name}>{m.display_name}{m.configured ? "" : " (not configured)"}</option>)}</Select></Field></div>
        <Field label="Instructions"><Textarea rows={5} {...up("instructions")} /></Field>
      </Modal>
    </Page>
  );
}
