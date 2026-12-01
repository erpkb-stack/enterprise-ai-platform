import { Handle, Position, type Node, type NodeProps } from "@xyflow/react";
import { ArrowRightFromLine, ArrowRightToLine, Bot, Braces, Combine, Database, GitFork, ListOrdered, Network, Search, UserCheck, Wrench } from "lucide-react";
import { Status } from "@/components/ui";
import { cn, ms } from "@/lib/utils";

export const TYPES: Record<string, { label: string; icon: typeof Bot; blurb: string }> = {
  agent: { label: "Agent", icon: Bot, blurb: "Run one agent" },
  supervisor: { label: "Supervisor", icon: Network, blurb: "Delegate to specialists in parallel and combine" },
  planner: { label: "Planner", icon: ListOrdered, blurb: "Plan ordered steps, then execute them" },
  tool: { label: "Tool", icon: Wrench, blurb: "Call one tool with arguments" },
  retrieval: { label: "Retrieval", icon: Search, blurb: "Search knowledge, optionally answer" },
  sql: { label: "SQL", icon: Database, blurb: "Ask a data source" },
  condition: { label: "Condition", icon: GitFork, blurb: "Branch on a value" },
  approval: { label: "Approval", icon: UserCheck, blurb: "Wait for a person" },
  transform: { label: "Transform", icon: Braces, blurb: "Build text from earlier results" },
  aggregate: { label: "Aggregate", icon: Combine, blurb: "Join parallel branches" },
  output: { label: "Output", icon: ArrowRightFromLine, blurb: "Finish with a result" },
  input: { label: "Input", icon: ArrowRightToLine, blurb: "Where the request enters" },
};
export function WfNodeView({ data, selected }: NodeProps<Node<Record<string, any>>>) {
  const t = TYPES[data.type] ?? TYPES.transform;
  const Icon = t.icon;
  const st = data.state;
  const branches: string[] = data.type === "condition" ? ["true", "false"] : data.type === "approval" ? ["approved", "rejected"] : [];
  return (
    <div className={cn("w-[190px] rounded-xl border bg-panel px-3 py-2.5 text-left transition-colors", selected ? "border-accent ring-3 ring-accent-soft" : "border-line-strong", st?.status === "failed" && "border-bad", st?.status === "running" && "border-accent")}>
      {data.type !== "input" && <Handle type="target" position={Position.Left} />}
      <div className="flex items-center gap-2"><Icon className="size-4 shrink-0 text-ink-2" strokeWidth={1.75} /><div className="min-w-0 leading-tight"><div className="truncate text-[13px] font-medium">{data.label}</div><div className="truncate text-[11px] text-ink-3">{data.config?.agent ?? data.config?.tool ?? (data.config?.agents ? `${data.config.agents.length} agents` : t.label)}</div></div></div>
      {st && <div className="mt-2 flex items-center justify-between gap-1"><Status value={st.status} /><span className="tnum text-[11px] text-ink-3">{st.latency_ms !== undefined ? ms(st.latency_ms) : st.attempt ? `attempt ${st.attempt}` : ""}</span></div>}
      {branches.length ? branches.map((b, i) => (
        <div key={b}><Handle id={b} type="source" position={Position.Right} style={{ top: `${34 + i * 34}%` }} /><span className="absolute -right-1 translate-x-full text-[10px] text-ink-3" style={{ top: `${24 + i * 34}%` }}>{b}</span></div>
      )) : data.type !== "output" && <Handle type="source" position={Position.Right} />}
    </div>
  );
}
