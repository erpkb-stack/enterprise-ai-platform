import { useEffect, useMemo, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { Badge, Button, Chips, Code, ErrorNote, Field, Input, Loading, Modal, Page, Pager, Section, Select, Status, Table, Tabs, Textarea, Toggle } from "@/components/ui";
import { useAction, useCan, useGet } from "@/hooks";
import { ago, ms, num, title, when } from "@/lib/utils";
import { api } from "@/services/api";
import type { Agent, AgentConfig, Execution, Kb, McpServer, Model, Tool } from "@/types";

const MEMORY = ["working", "conversation", "episodic", "semantic", "long_term", "shared"];
export default function AgentStudio() {
  const { slug } = useParams();
  const nav = useNavigate();
  const can = useCan();
  const edit = can("agents.write");
  const { value: agent, error } = useGet<Agent>(`/agents/${slug}`);
  const { value: versions } = useGet<any[]>(`/agents/${slug}/versions`);
  const { value: models } = useGet<Model[]>("/models");
  const { value: tools } = useGet<Tool[]>("/tools");
  const { value: servers } = useGet<McpServer[]>("/mcp-servers");
  const { value: kbs } = useGet<Kb[]>("/knowledge-bases");
  const { value: datasets } = useGet<any[]>(can("evaluation.read") ? "/evaluation/datasets" : null);
  const [tab, setTab] = useState("config");
  const [cfg, setCfg] = useState<AgentConfig | null>(null);
  const [info, setInfo] = useState({ name: "", description: "", domain: "" });
  const [note, setNote] = useState("");
  const [clone, setClone] = useState<string | null>(null);
  const [page, setPage] = useState(1);
  const { value: runs, meta } = useGet<Execution[]>(tab === "history" ? `/executions?agent=${slug}&page=${page}` : null);
  useEffect(() => { if (agent) { setCfg(structuredClone(agent.config)); setInfo({ name: agent.name, description: agent.description, domain: agent.domain }); } }, [agent]);
  const dirty = useMemo(() => !!agent && !!cfg && (JSON.stringify(cfg) !== JSON.stringify(agent.config) || info.name !== agent.name || info.description !== agent.description || info.domain !== agent.domain), [agent, cfg, info]);
  const save = useAction(() => api.patch<Agent>(`/agents/${slug}`, { ...info, config: cfg, changelog: note }), { refresh: ["/agents"], done: (a) => `Saved as version ${a.current_version}`, onSuccess: () => setNote("") });
  const publish = useAction((v: { environment: string; version: number }) => api.post(`/agents/${slug}/publish`, v), { refresh: ["/agents"], done: "Published" });
  const act = useAction((a: string) => api.post(`/agents/${slug}/${a}`), { refresh: ["/agents"] });
  const del = useAction(() => api.del(`/agents/${slug}`), { refresh: ["/agents"], done: "Agent deleted", onSuccess: () => nav("/agents") });
  const doClone = useAction((name: string) => api.post<Agent>(`/agents/${slug}/clone`, { name }), { refresh: ["/agents"], done: "Agent cloned", onSuccess: (a) => { setClone(null); nav(`/agents/${a.slug}`); } });
  if (error) return <Page title="Agent"><ErrorNote error={error} /></Page>;
  if (!agent || !cfg) return <Loading />;
  const sub = <K extends keyof AgentConfig>(k: K, patch: Partial<AgentConfig[K]>) => setCfg({ ...cfg, [k]: { ...(cfg[k] as object), ...patch } as AgentConfig[K] });
  const n = (v: string) => Number(v);
  const chat = models?.filter((m) => m.capabilities.includes("chat")) ?? [];
  const opt = (m: Model) => ({ value: m.name, label: m.display_name, hint: m.configured ? undefined : "Not configured" });
  return (
    <Page title={agent.name} lede={agent.description}
      actions={<><Status value={agent.status} /><Button asChild><Link to={`/playground?agent=${agent.slug}`}>Open in playground</Link></Button>{edit && <><Button onClick={() => setClone(`${agent.name} copy`)}>Clone</Button>{agent.status === "active" ? <Button onClick={() => act.mutate("archive")}>Archive</Button> : <><Button onClick={() => act.mutate("restore")}>Restore</Button><Button variant="danger" onClick={() => del.mutate()}>Delete permanently</Button></>}</>}</>}>
      <Tabs value={tab} onChange={setTab} items={[{ value: "config", label: "Configuration" }, { value: "versions", label: `Versions (${versions?.length ?? 0})` }, { value: "environments", label: "Environments" }, { value: "history", label: "Executions" }]} />
      {tab === "config" && (
        <fieldset disabled={!edit} className="space-y-4">
          <div className="grid gap-4 lg:grid-cols-2">
            <Section title="Identity" className="lg:row-span-2">
              <div className="space-y-3">
                <div className="grid grid-cols-[1fr_140px] gap-3"><Field label="Name"><Input value={info.name} onChange={(e) => setInfo({ ...info, name: e.target.value })} /></Field><Field label="Domain"><Input value={info.domain} onChange={(e) => setInfo({ ...info, domain: e.target.value })} /></Field></div>
                <Field label="Description" hint="Used by the router to match tasks to agents."><Input value={info.description} onChange={(e) => setInfo({ ...info, description: e.target.value })} /></Field>
                <Field label="System instructions"><Textarea rows={12} value={cfg.instructions} onChange={(e) => setCfg({ ...cfg, instructions: e.target.value })} /></Field>
                <p className="font-mono text-xs text-ink-3">{agent.id}</p>
              </div>
            </Section>
            <Section title="Model">
              <div className="grid grid-cols-2 gap-3">
                <Field label="Model"><Select value={cfg.model_settings.model} onChange={(e) => sub("model_settings", { model: e.target.value })}><option value="auto">Automatic routing</option>{chat.map((m) => <option key={m.id} value={m.name}>{m.display_name}{m.configured ? "" : " (not configured)"}</option>)}</Select></Field>
                <Field label="Routing priority"><Select value={cfg.model_settings.priority} onChange={(e) => sub("model_settings", { priority: e.target.value })}>{["balanced", "quality", "latency", "cost"].map((p) => <option key={p} value={p}>{title(p)}</option>)}</Select></Field>
                <Field label="Temperature"><Input type="number" step="0.1" min="0" max="2" value={cfg.model_settings.temperature} onChange={(e) => sub("model_settings", { temperature: n(e.target.value) })} /></Field>
                <Field label="Output token limit"><Input type="number" value={cfg.model_settings.max_tokens} onChange={(e) => sub("model_settings", { max_tokens: n(e.target.value) })} /></Field>
                <Field label="Call timeout (seconds)"><Input type="number" value={cfg.model_settings.timeout_s} onChange={(e) => sub("model_settings", { timeout_s: n(e.target.value) })} /></Field>
                <Field label="Minimum quality tier"><Input type="number" min="1" max="5" value={cfg.model_settings.min_quality} onChange={(e) => sub("model_settings", { min_quality: n(e.target.value) })} /></Field>
              </div>
              <div className="mt-3"><span className="mb-1 block text-xs font-medium text-ink-2">Fallbacks, in order</span><Chips options={chat.map(opt)} value={cfg.model_settings.fallbacks} onChange={(v) => sub("model_settings", { fallbacks: v })} /></div>
            </Section>
            <Section title="Limits">
              <div className="grid grid-cols-2 gap-3">
                <Field label="Tool rounds"><Input type="number" value={cfg.execution_config.max_tool_rounds} onChange={(e) => sub("execution_config", { max_tool_rounds: n(e.target.value) })} /></Field>
                <Field label="Tool calls"><Input type="number" value={cfg.execution_config.max_tool_calls} onChange={(e) => sub("execution_config", { max_tool_calls: n(e.target.value) })} /></Field>
                <Field label="Run timeout (seconds)"><Input type="number" value={cfg.execution_config.timeout_s} onChange={(e) => sub("execution_config", { timeout_s: n(e.target.value) })} /></Field>
                <Field label="Concurrent runs"><Input type="number" value={cfg.execution_config.max_concurrent} onChange={(e) => sub("execution_config", { max_concurrent: n(e.target.value) })} /></Field>
              </div>
            </Section>
          </div>
          <div className="grid gap-4 lg:grid-cols-2">
            <Section title="Tools" note="The agent may use only these, and only where the person running it also may.">
              <Chips options={(tools ?? []).filter((t) => t.kind !== "mcp").map((t) => ({ value: t.name, hint: t.description }))} value={cfg.tools} onChange={(v) => setCfg({ ...cfg, tools: v })} />
              <div className="mt-3"><span className="mb-1 block text-xs font-medium text-ink-2">MCP servers</span>{servers?.length ? <Chips options={servers.map((s) => ({ value: s.name, hint: s.description }))} value={cfg.mcp_servers} onChange={(v) => setCfg({ ...cfg, mcp_servers: v })} /> : <p className="text-xs text-ink-3">None registered.</p>}</div>
              <Field className="mt-3" label="Tool selection"><Select value={cfg.execution_config.tool_routing} onChange={(e) => sub("execution_config", { tool_routing: e.target.value })}><option value="auto">Router offers only relevant tools</option><option value="all">Always offer every tool</option></Select></Field>
            </Section>
            <Section title="Context and retrieval">
              <div className="grid grid-cols-2 gap-3">
                <Field label="Retrieval"><Select value={cfg.context_config.retrieval} onChange={(e) => sub("context_config", { retrieval: e.target.value })}><option value="auto">When the question needs it</option><option value="always">Always</option><option value="never">Never</option></Select></Field>
                <Field label="Context token budget"><Input type="number" value={cfg.context_config.max_context_tokens} onChange={(e) => sub("context_config", { max_context_tokens: n(e.target.value) })} /></Field>
              </div>
              <div className="mt-3"><span className="mb-1 block text-xs font-medium text-ink-2">Knowledge bases (none selected means all readable)</span><Chips options={(kbs ?? []).map((k) => ({ value: k.name }))} value={cfg.context_config.knowledge_bases} onChange={(v) => sub("context_config", { knowledge_bases: v })} /></div>
              <Toggle label="Require source citations" checked={cfg.context_config.require_citations} onChange={(v) => sub("context_config", { require_citations: v })} />
            </Section>
            <Section title="Memory">
              <Toggle label="Recall memory" checked={cfg.memory_config.enabled} onChange={(v) => sub("memory_config", { enabled: v })} />
              <Toggle label="Remember each conversation as an episode" checked={cfg.memory_config.store_episodes} onChange={(v) => sub("memory_config", { store_episodes: v })} />
              <Chips options={MEMORY.map((m) => ({ value: m, label: title(m) }))} value={cfg.memory_config.recall_types} onChange={(v) => sub("memory_config", { recall_types: v })} />
              <div className="mt-3 grid grid-cols-2 gap-3"><Field label="Memories recalled"><Input type="number" value={cfg.memory_config.recall_limit} onChange={(e) => sub("memory_config", { recall_limit: n(e.target.value) })} /></Field><Field label="Conversation turns kept"><Input type="number" value={cfg.memory_config.history_turns} onChange={(e) => sub("memory_config", { history_turns: n(e.target.value) })} /></Field></div>
            </Section>
            <Section title="Security and evaluation">
              <Toggle label="Refuse requests that look like prompt injection" checked={cfg.security_policy.block_on_injection} onChange={(v) => sub("security_policy", { block_on_injection: v })} />
              <Toggle label="Redact personal data in answers" checked={cfg.security_policy.redact_pii_output} onChange={(v) => sub("security_policy", { redact_pii_output: v })} />
              <Toggle label="Redact personal data before the model sees it" checked={cfg.security_policy.redact_pii_input} onChange={(v) => sub("security_policy", { redact_pii_input: v })} />
              <div className="my-2"><span className="mb-1 block text-xs font-medium text-ink-2">Always ask a person before using</span><Chips options={[...cfg.tools, ...(tools ?? []).filter((t) => t.server && cfg.mcp_servers.includes(t.server)).map((t) => t.name)].map((t) => ({ value: t }))} value={cfg.security_policy.require_approval_tools} onChange={(v) => sub("security_policy", { require_approval_tools: v })} /></div>
              <Field label="Evaluation dataset"><Select value={cfg.evaluation_profile.dataset ?? ""} onChange={(e) => sub("evaluation_profile", { dataset: e.target.value || null })}><option value="">None</option>{datasets?.filter((d) => ["generation", "agent"].includes(d.kind)).map((d) => <option key={d.id}>{d.name}</option>)}</Select></Field>
              <Toggle label="Block production until this version passes" checked={cfg.evaluation_profile.gate_publish} onChange={(v) => sub("evaluation_profile", { gate_publish: v })} />
            </Section>
          </div>
          {dirty && (
            <div className="sticky bottom-4 z-10 flex flex-wrap items-center gap-3 rounded-xl border border-line-strong bg-raised px-4 py-3 shadow-(--shadow-pop)">
              <span className="font-medium">Unsaved changes</span><Input className="min-w-40 flex-1" placeholder="What changed, and why" value={note} onChange={(e) => setNote(e.target.value)} />
              <Button onClick={() => { setCfg(structuredClone(agent.config)); setInfo({ name: agent.name, description: agent.description, domain: agent.domain }); }}>Discard</Button><Button variant="primary" busy={save.isPending} onClick={() => save.mutate()}>Save as new version</Button>
            </div>
          )}
        </fieldset>
      )}
      {tab === "versions" && (
        <div className="space-y-3">{versions?.map((v) => (
          <Section key={v.id} title={<>Version {v.version} {v.version === agent.current_version && <Badge tone="accent">Current</Badge>}</>} note={`${v.changelog || "No note"}. ${when(v.created_at)}`}
            actions={edit && v.version !== agent.current_version ? <Button size="sm" onClick={() => { const { instructions, model_settings, tools: t, mcp_servers, memory_config, context_config, security_policy, evaluation_profile, execution_config } = v; setCfg({ instructions, model_settings, tools: t, mcp_servers, memory_config, context_config, security_policy, evaluation_profile, execution_config }); setNote(`Restored from version ${v.version}`); setTab("config"); }}>Load into editor</Button> : undefined}>
            <Code>{v.instructions}</Code>
            <p className="mt-2 text-xs text-ink-3">Model {v.model_settings.model}. Tools {v.tools.join(", ") || "none"}. Retrieval {v.context_config.retrieval}.</p>
          </Section>))}
        </div>
      )}
      {tab === "environments" && (
        <div className="grid gap-4 md:grid-cols-3">{["development", "staging", "production"].map((env) => (
          <Section key={env} title={title(env)}>
            <div className="text-2xl font-semibold">{agent.deployments[env] ? `v${agent.deployments[env]}` : "–"}</div>
            <p className="mb-3 text-xs text-ink-3">{env === "production" && cfg.evaluation_profile.gate_publish ? "Gated: the version must pass its evaluation first." : agent.deployments[env] ? "Published" : "Nothing published"}</p>
            {can("agents.publish") && <Select aria-label={`Publish to ${env}`} value="" onChange={(e) => e.target.value && publish.mutate({ environment: env, version: +e.target.value })}><option value="">Publish a version…</option>{versions?.map((v) => <option key={v.id} value={v.version}>Version {v.version}</option>)}</Select>}
          </Section>))}
        </div>
      )}
      {tab === "history" && (
        <Section flush><Table rows={runs} keyOf={(r) => r.id} to={(r) => (r.trace_id ? `/traces/${r.trace_id}` : "#")} empty="This agent has not run yet."
          cols={[{ head: "Request", cell: (r) => <span className="line-clamp-1 max-w-[56ch]">{r.input}</span> }, { head: "Status", cell: (r) => <Status value={r.status} /> }, { head: "Version", right: true, cell: (r) => `v${r.version}` }, { head: "Tools", right: true, cell: (r) => num(r.tool_calls) }, { head: "Tokens", right: true, cell: (r) => num(r.input_tokens + r.output_tokens) }, { head: "Latency", right: true, cell: (r) => ms(r.latency_ms) }, { head: "When", right: true, cell: (r) => ago(r.created_at) }]} /><Pager meta={meta} page={page} onPage={setPage} /></Section>
      )}
      <Modal open={clone !== null} onClose={() => setClone(null)} title="Clone agent" footer={<Button variant="primary" busy={doClone.isPending} onClick={() => doClone.mutate(clone!)}>Clone</Button>}><Field label="Name for the copy"><Input value={clone ?? ""} onChange={(e) => setClone(e.target.value)} /></Field></Modal>
    </Page>
  );
}
