import "@xyflow/react/dist/style.css";
import { addEdge, applyEdgeChanges, applyNodeChanges, Background, Controls, MarkerType, ReactFlow, ReactFlowProvider, useReactFlow, type Edge, type Node } from "@xyflow/react";
import { Play, Save, Trash2 } from "lucide-react";
import { useEffect, useMemo, useState, type DragEvent } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { toast } from "sonner";
import { Button, Code, Empty, ErrorNote, Field, Input, Loading, Modal, Status, Tabs, Textarea } from "@/components/ui";
import { Prose, Sources, SqlArtifact } from "@/features/Answer";
import { Inspector } from "@/features/workflow/Inspector";
import { TYPES, WfNodeView } from "@/features/workflow/nodes";
import { useAction, useCan, useGet, useRefresh } from "@/hooks";
import { ms, pct, title } from "@/lib/utils";
import { api, stream } from "@/services/api";
import type { Agent, Tool, WfExecution, WfNode, Workflow } from "@/types";

const nodeTypes = { wf: WfNodeView };
const edgeStyle = { markerEnd: { type: MarkerType.ArrowClosed, width: 16, height: 16 } };
const toNode = (n: WfNode): Node => ({ id: n.key, type: "wf", position: { x: n.x, y: n.y }, data: { ...n } as any, deletable: n.type !== "input" });

export default function Wrapper() {
  return <ReactFlowProvider><Builder /></ReactFlowProvider>;
}
function Builder() {
  const { id } = useParams();
  const [params, setParams] = useSearchParams();
  const runId = params.get("run");
  const can = useCan();
  const edit = can("workflows.write");
  const nav = useNavigate();
  const refresh = useRefresh();
  const flow = useReactFlow();
  const { value: wf, error } = useGet<Workflow>(`/workflows/${id}`);
  const { value: agents } = useGet<Agent[]>("/agents?status=active&page_size=100");
  const { value: tools } = useGet<Tool[]>("/tools");
  const { value: run } = useGet<WfExecution>(runId ? `/workflow-executions/${runId}` : null, { refetchInterval: (q) => (["completed", "failed", "cancelled"].includes(q.state.data?.data.status ?? "") ? false : 4000) });
  const [nodes, setNodes] = useState<Node[]>([]);
  const [edges, setEdges] = useState<Edge[]>([]);
  const [name, setName] = useState("");
  const [desc, setDesc] = useState("");
  const [sel, setSel] = useState<string | null>(null);
  const [dirty, setDirty] = useState(false);
  const [problems, setProblems] = useState<string[]>([]);
  const [ask, setAsk] = useState<string | null>(null);
  const [tab, setTab] = useState("node");

  useEffect(() => {
    if (!wf) return;
    setName(wf.name); setDesc(wf.description); setDirty(false);
    setNodes(wf.definition.nodes.map(toNode));
    setEdges(wf.definition.edges.map((e, i) => ({ id: `e${i}-${e.source}-${e.target}`, source: e.source, target: e.target, sourceHandle: e.branch ?? undefined, ...edgeStyle })));
    setTimeout(() => flow.fitView({ padding: 0.2, maxZoom: 1 }), 60);
  }, [wf, flow]);
  useEffect(() => { if (runId) setTab("run"); }, [runId]);
  useEffect(() => {
    if (!runId || !run || ["completed", "failed", "cancelled"].includes(run.status)) return;
    const ctl = new AbortController();
    stream("GET", `/workflow-executions/${runId}/events`, null, (e) => e.type !== "ping" && refresh(`/workflow-executions/${runId}`), ctl.signal).catch(() => null);
    return () => ctl.abort();
  }, [runId, run?.status]); // eslint-disable-line

  const definition = useMemo(() => ({
    nodes: nodes.map((n) => ({ ...({ key: n.id, type: (n.data as any).type, label: (n.data as any).label, config: (n.data as any).config ?? {} }), x: Math.round(n.position.x), y: Math.round(n.position.y) })),
    edges: edges.map((e) => ({ source: e.source, target: e.target, branch: e.sourceHandle ?? null })),
  }), [nodes, edges]);
  useEffect(() => {
    if (!nodes.length) return;
    const t = setTimeout(() => api.post<any>("/workflows/validate", definition).then((r) => setProblems(r.data.problems), () => null), 400);
    return () => clearTimeout(t);
  }, [definition, nodes.length]);

  const save = useAction(() => api.put<Workflow>(`/workflows/${id}`, { name, description: desc, definition }), { refresh: ["/workflows"], done: (w) => `Saved version ${w.version}` });
  const start = useAction((q: string) => api.post<WfExecution>(`/workflows/${id}/execute`, { input: { question: q } }, { "Idempotency-Key": crypto.randomUUID() }), { refresh: ["/workflow-executions"], onSuccess: (r) => { setAsk(null); setParams({ run: r.id }); } });
  const cancel = useAction(() => api.post(`/workflow-executions/${runId}/cancel`), { refresh: ["/workflow-executions"], done: "Cancelling after the current step" });
  const resume = useAction(() => api.post(`/workflow-executions/${runId}/resume`), { refresh: ["/workflow-executions"] });
  const archive = useAction(() => api.del(`/workflows/${id}`), { refresh: ["/workflows"], done: "Workflow archived", onSuccess: () => nav("/workflows") });
  const add = (type: string, pos?: { x: number; y: number }) => {
    let i = 1;
    while (nodes.some((n) => n.id === `${type}${i}`)) i++;
    const key = `${type}${i}`;
    const at = pos ?? flow.screenToFlowPosition({ x: window.innerWidth / 2, y: window.innerHeight / 2 });
    setNodes((ns) => [...ns, toNode({ key, type, label: TYPES[type].label, config: {}, ...at })]);
    setSel(key); setTab("node"); setDirty(true);
  };
  const onDrop = (e: DragEvent) => { e.preventDefault(); const t = e.dataTransfer.getData("node"); if (t) add(t, flow.screenToFlowPosition({ x: e.clientX, y: e.clientY })); };

  if (error) return <div className="p-8"><ErrorNote error={error} /></div>;
  if (!wf) return <Loading />;
  const current = nodes.find((n) => n.id === sel);
  const states = run?.node_states ?? {};
  const shown = nodes.map((n) => ({ ...n, data: { ...n.data, state: runId ? states[n.id] : undefined } }));
  const liveEdges = edges.map((e) => ({ ...e, animated: states[e.source]?.status === "completed" && states[e.target]?.status === "running" }));
  const out = run?.output ?? {};
  return (
    <div className="flex h-[calc(100dvh-48px)] flex-col lg:h-dvh">
      <header className="flex flex-wrap items-center gap-2 border-b border-line px-4 py-2.5 sm:px-6">
        <Link to="/workflows" className="text-ink-3 hover:text-ink">Workflows</Link><span className="text-ink-3">/</span>
        <Input aria-label="Workflow name" className="w-64 border-transparent bg-transparent font-semibold" value={name} disabled={!edit} onChange={(e) => { setName(e.target.value); setDirty(true); }} />
        <span className="text-xs text-ink-3">Version {wf.version}{dirty && ", unsaved"}</span>
        <div className="ml-auto flex items-center gap-2">
          {problems.length ? <span className="max-w-72 truncate text-xs text-bad" title={problems.join("\n")}>{problems[0]}{problems.length > 1 && ` and ${problems.length - 1} more`}</span> : <span className="text-xs text-good">Valid</span>}
          {edit && <><Button variant="danger" size="icon" aria-label="Archive workflow" onClick={() => archive.mutate()}><Trash2 className="size-4" /></Button><Button busy={save.isPending} disabled={!dirty || !!problems.length} onClick={() => save.mutate()}><Save className="size-4" />Save</Button></>}
          {can("workflows.execute") && <Button variant="primary" disabled={!!problems.length} onClick={() => (dirty ? toast.error("Save your changes before running") : setAsk(run?.input.question ?? ""))}><Play className="size-4" />Run</Button>}
        </div>
      </header>
      <div className="flex min-h-0 flex-1 max-lg:flex-col">
        {edit && <div className="flex shrink-0 gap-1 overflow-x-auto border-line p-2 max-lg:border-b lg:w-[140px] lg:flex-col lg:overflow-y-auto lg:border-r" aria-label="Node palette">
          {Object.entries(TYPES).filter(([t]) => t !== "input").map(([t, d]) => <button key={t} type="button" draggable title={d.blurb} onDragStart={(e) => e.dataTransfer.setData("node", t)} onClick={() => add(t)} className="flex shrink-0 cursor-grab items-center gap-2 rounded-lg px-2 py-1.5 text-left text-[13px] text-ink-2 transition-colors hover:bg-hover hover:text-ink"><d.icon className="size-4" strokeWidth={1.75} />{d.label}</button>)}
        </div>}
        <div className="min-h-64 min-w-0 flex-1" onDragOver={(e) => e.preventDefault()} onDrop={onDrop}>
          <ReactFlow nodes={shown} edges={liveEdges} nodeTypes={nodeTypes} nodesDraggable={edit} nodesConnectable={edit} minZoom={0.3} fitView
            onNodesChange={(c) => { setNodes((n) => applyNodeChanges(c.filter((x) => x.type !== "replace") as any, n)); if (c.some((x) => x.type === "position" || x.type === "remove")) setDirty(true); }}
            onEdgesChange={(c) => { setEdges((e) => applyEdgeChanges(c, e)); if (c.some((x) => x.type === "remove")) setDirty(true); }}
            onConnect={(c) => { setEdges((e) => addEdge({ ...c, ...edgeStyle, id: `e${Date.now()}` }, e)); setDirty(true); }}
            onNodeClick={(_, n) => { setSel(n.id); if (!runId) setTab("node"); }} onPaneClick={() => setSel(null)}>
            <Background gap={22} size={1} color="var(--line-strong)" /><Controls showInteractive={false} />
          </ReactFlow>
        </div>
        <aside className="flex w-full shrink-0 flex-col overflow-y-auto border-line bg-panel p-4 max-lg:max-h-[45dvh] max-lg:border-t lg:w-[340px] lg:border-l">
          <Tabs value={tab} onChange={setTab} items={[{ value: "node", label: "Node" }, { value: "run", label: "Run" }, { value: "about", label: "About" }]} />
          {tab === "node" && (current ? <><fieldset disabled={!edit}><Inspector node={{ ...(current.data as any), key: current.id }} agents={agents ?? []} tools={tools ?? []} onChange={(n) => { setNodes((ns) => ns.map((x) => (x.id === n.key ? { ...x, data: { ...x.data, label: n.label, config: n.config } } : x))); setDirty(true); }} /></fieldset>{edit && (current.data as any).type !== "input" && <Button variant="danger" className="mt-4" onClick={() => { setNodes((n) => n.filter((x) => x.id !== sel)); setEdges((e) => e.filter((x) => x.source !== sel && x.target !== sel)); setSel(null); setDirty(true); }}>Remove node</Button>}</> : <Empty>Select a node to configure it, or drag one in from the left.</Empty>)}
          {tab === "about" && <div className="space-y-3"><Field label="Description"><Textarea rows={5} value={desc} disabled={!edit} onChange={(e) => { setDesc(e.target.value); setDirty(true); }} /></Field>{problems.length > 0 && <ul className="list-disc pl-4 text-xs text-bad">{problems.map((p) => <li key={p}>{p}</li>)}</ul>}</div>}
          {tab === "run" && (!run ? <Empty>Run this workflow to watch each node here.</Empty> : (
            <div className="space-y-4">
              <div className="flex flex-wrap items-center gap-2"><Status value={run.status} /><span className="tnum text-xs text-ink-3">{ms(run.latency_ms)}</span>{run.trace_id && <Link className="text-xs text-accent hover:underline" to={`/traces/${run.trace_id}`}>Trace</Link>}
                {["queued", "running", "waiting_approval"].includes(run.status) && <Button size="sm" className="ml-auto" onClick={() => cancel.mutate()}>Cancel</Button>}{run.status === "failed" && <Button size="sm" className="ml-auto" onClick={() => resume.mutate()}>Resume from checkpoint</Button>}</div>
              {run.withheld && <p className="mb-4 rounded-lg bg-accent-soft px-3 py-2 text-[13px] text-accent">This used a restricted document, so its contents are shown only to the person who ran it. Timing, cost and status are still here.</p>}
              <p className="text-ink-2">{run.input.question}</p>
              {run.error && <ErrorNote error={new Error(run.error)} />}
              {run.approvals.filter((a) => a.status === "pending").map((a) => <p key={a.id} className="rounded-lg bg-warn-soft px-3 py-2 text-warn">{a.title} <Link className="underline" to="/approvals">Review</Link></p>)}
              {sel && states[sel] && <div><div className="mb-1 text-xs font-medium text-ink-2">{title(sel)}</div>{states[sel].error && <p className="mb-1 text-xs text-bad">{states[sel].error}</p>}<Code className="max-h-52 overflow-y-auto">{states[sel].output ?? "No output yet"}</Code></div>}
              {out.output && <div><div className="mb-1 text-xs font-medium text-ink-2">Result</div><Prose text={String(out.output)} />{out.synthesis && <p className="mt-2 text-xs text-ink-3">{pct(out.synthesis.grounded_rate)} of claims trace to specialist evidence.{out.synthesis.missing?.length ? ` No result from ${out.synthesis.missing.join(", ")}.` : ""}</p>}{out.citations && <RunSources items={out.citations} />}</div>}
              {out.artifacts?.map((a: any) => <SqlArtifact key={a.query_id} id={a.query_id} />)}
              {out.evidence?.map((e: any, i: number) => <details key={e.execution_id} className="border-t border-line pt-2"><summary className="cursor-pointer text-[13px]"><span className="font-medium">{i + 1}. {title(e.agent)}</span> <span className="text-xs text-ink-3">{e.status}, {ms(e.latency_ms)}, {e.tools.join(", ") || "no tools"}</span></summary><div className="mt-2"><Prose text={e.finding || e.error || ""} />{e.raw && <Code className="mt-2 max-h-48 overflow-y-auto">{e.raw}</Code>}{e.trace_id && <Link className="text-xs text-accent" to={`/traces/${e.trace_id}`}>Trace</Link>}</div></details>)}
            </div>
          ))}
        </aside>
      </div>
      <Modal open={ask !== null} onClose={() => setAsk(null)} title={`Run ${wf.name}`} footer={<Button variant="primary" busy={start.isPending} disabled={!ask?.trim()} onClick={() => start.mutate(ask!)}>Run workflow</Button>}><Field label="Request"><Textarea rows={3} autoFocus value={ask ?? ""} onChange={(e) => setAsk(e.target.value)} /></Field></Modal>
    </div>
  );
}
function RunSources({ items }: { items: any[] }) { const [o, set] = useState<number | null>(null); return <Sources items={items} open={o} setOpen={set} />; }
