import { Chips, Field, Input, Select, Textarea, Toggle } from "@/components/ui";
import type { Agent, Tool, WfNode } from "@/types";
import { TYPES } from "./nodes";

export function Inspector({ node, agents, tools, onChange }: { node: WfNode; agents: Agent[]; tools: Tool[]; onChange: (n: WfNode) => void }) {
  const c = node.config;
  const set = (patch: Record<string, unknown>) => {
    const next = { ...c, ...patch };
    for (const k of Object.keys(next)) if (next[k] === "" || next[k] === undefined) delete next[k];
    onChange({ ...node, config: next });
  };
  const task = <Field label="Input" hint="{{input.question}} is the request. {{nodes.name.output}} is an earlier result."><Textarea rows={3} value={c.task ?? ""} placeholder="{{input.question}}" onChange={(e) => set({ task: e.target.value })} /></Field>;
  const pick = <div><span className="mb-1 block text-xs font-medium text-ink-2">Specialists</span><Chips options={agents.map((a) => ({ value: a.slug, label: a.name, hint: a.description }))} value={c.agents ?? []} onChange={(v) => set({ agents: v })} /></div>;
  return (
    <div className="space-y-3">
      <div><div className="text-xs text-ink-3">{TYPES[node.type]?.blurb}</div><div className="font-mono text-xs text-ink-3">{node.key}</div></div>
      <Field label="Label"><Input value={node.label} onChange={(e) => onChange({ ...node, label: e.target.value })} /></Field>
      {node.type === "agent" && <><Field label="Agent"><Select value={c.agent ?? ""} onChange={(e) => set({ agent: e.target.value })}><option value="">Choose…</option>{agents.map((a) => <option key={a.id} value={a.slug}>{a.name}</option>)}</Select></Field>{task}</>}
      {node.type === "supervisor" && <>{pick}<Toggle label="Use every specialist" hint="Otherwise a planner picks the relevant ones" checked={!!c.all_agents} onChange={(v) => set({ all_agents: v })} /><Field label="Specialists that must succeed"><Input type="number" min={1} value={c.min_success ?? 1} onChange={(e) => set({ min_success: +e.target.value })} /></Field><Field label="Instructions for the report"><Textarea rows={2} value={c.instructions ?? ""} onChange={(e) => set({ instructions: e.target.value })} /></Field>{task}</>}
      {node.type === "planner" && <>{pick}<Field label="Most steps"><Input type="number" min={1} max={6} value={c.max_steps ?? 4} onChange={(e) => set({ max_steps: +e.target.value })} /></Field>{task}</>}
      {node.type === "tool" && <><Field label="Tool"><Select value={c.tool ?? ""} onChange={(e) => set({ tool: e.target.value })}><option value="">Choose…</option>{tools.filter((t) => t.enabled).map((t) => <option key={t.id}>{t.name}</option>)}</Select></Field>
        {Object.entries<any>(tools.find((t) => t.name === c.tool)?.input_schema?.properties ?? {}).map(([k, p]) => <Field key={k} label={k} hint={p.description}><Input value={c.arguments?.[k] ?? ""} placeholder="{{input.question}}" onChange={(e) => set({ arguments: { ...c.arguments, [k]: p.type === "integer" || p.type === "number" ? Number(e.target.value) || e.target.value : e.target.value } })} /></Field>)}</>}
      {node.type === "retrieval" && <><Toggle label="Write an answer with citations" checked={!!c.answer} onChange={(v) => set({ answer: v })} />{task}</>}
      {node.type === "sql" && <><Field label="Data source" hint="Leave empty to choose from the question"><Input value={c.data_source ?? ""} onChange={(e) => set({ data_source: e.target.value })} /></Field><Toggle label="Add model interpretation" checked={!!c.interpret} onChange={(v) => set({ interpret: v })} />{task}</>}
      {node.type === "condition" && <><Field label="Value"><Input value={c.left ?? ""} placeholder="{{nodes.x.output}}" onChange={(e) => set({ left: e.target.value })} /></Field><Field label="Test"><Select value={c.op ?? ""} onChange={(e) => set({ op: e.target.value })}><option value="">Choose…</option>{["contains", "not_contains", "equals", "exists", "gt", "gte", "lt", "lte"].map((o) => <option key={o}>{o}</option>)}</Select></Field><Field label="Compare with"><Input value={c.right ?? ""} onChange={(e) => set({ right: e.target.value })} /></Field></>}
      {node.type === "approval" && <><Field label="Question for the reviewer"><Input value={c.title ?? ""} onChange={(e) => set({ title: e.target.value })} /></Field><Field label="What to show them"><Textarea rows={2} value={c.message ?? ""} placeholder="{{last}}" onChange={(e) => set({ message: e.target.value })} /></Field></>}
      {(node.type === "transform" || node.type === "output") && <Field label="Template" hint={node.type === "output" ? "Empty passes the previous result through" : undefined}><Textarea rows={4} value={c.template ?? ""} onChange={(e) => set({ template: e.target.value })} /></Field>}
      {!["input", "output", "condition", "aggregate", "transform", "approval"].includes(node.type) && (
        <div className="grid grid-cols-2 gap-2 border-t border-line pt-3"><Field label="Retries"><Input type="number" min={0} max={5} value={c.retries ?? ""} placeholder="default" onChange={(e) => set({ retries: e.target.value === "" ? "" : +e.target.value })} /></Field><Field label="Timeout (s)"><Input type="number" value={c.timeout_s ?? ""} placeholder="1200" onChange={(e) => set({ timeout_s: e.target.value === "" ? "" : +e.target.value })} /></Field>
          <Field label="If it fails" className="col-span-2"><Select value={c.on_error ?? "fail"} onChange={(e) => set({ on_error: e.target.value })}><option value="fail">Stop the workflow</option><option value="continue">Continue without it</option></Select></Field></div>
      )}
    </div>
  );
}
