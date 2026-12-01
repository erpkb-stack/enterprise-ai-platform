import { Plus } from "lucide-react";
import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { Button, Field, Input, Modal, Page, Pager, Section, Status, Table } from "@/components/ui";
import { useAction, useCan, useGet } from "@/hooks";
import { ago, ms, num, plural } from "@/lib/utils";
import { api } from "@/services/api";
import type { WfExecution, Workflow } from "@/types";

export default function Workflows() {
  const can = useCan();
  const nav = useNavigate();
  const [name, setName] = useState<string | null>(null);
  const [page, setPage] = useState(1);
  const { value: wfs } = useGet<Workflow[]>("/workflows");
  const { value: runs, meta } = useGet<WfExecution[]>(`/workflow-executions?page=${page}&page_size=15`, { refetchInterval: 5000 });
  const create = useAction((n: string) => api.post<Workflow>("/workflows", { name: n, definition: { nodes: [{ key: "start", type: "input", label: "Input", x: 0, y: 120 }, { key: "result", type: "output", label: "Output", x: 420, y: 120 }], edges: [{ source: "start", target: "result" }] } }), { refresh: ["/workflows"], onSuccess: (w) => nav(`/workflows/${w.id}`) });
  return (
    <Page title="Workflows" lede="Graphs of agents, tools, queries and people. Runs are checkpointed, so a restart continues where it stopped." actions={can("workflows.write") && <Button variant="primary" onClick={() => setName("")}><Plus className="size-4" />New workflow</Button>}>
      <div className="mb-4 grid gap-4 md:grid-cols-2">
        {wfs?.map((w) => (
          <Link key={w.id} to={`/workflows/${w.id}`} className="rounded-xl border border-line bg-panel p-5 shadow-(--shadow) transition-colors hover:border-accent">
            <h2 className="text-base font-semibold">{w.name}</h2><p className="mt-1 text-ink-2">{w.description || "No description."}</p>
            <p className="tnum mt-3 text-xs text-ink-3">{plural(w.nodes, "node")}, version {w.version}. {w.runs ? `${plural(w.runs, "run")}, ${num(w.completed)} completed. Last run ${ago(w.last_run)}.` : "Not run yet."}</p>
          </Link>
        ))}
      </div>
      <Section title="Runs" flush>
        <Table rows={runs} keyOf={(r) => r.id} to={(r) => `/workflows/${r.workflow_id}?run=${r.id}`} empty="No workflow has run yet."
          cols={[{ head: "Workflow", cell: (r) => <span className="font-medium">{r.workflow_name}</span> }, { head: "Input", cell: (r) => <span className="line-clamp-1 max-w-[52ch] text-ink-2">{r.input.question}</span> }, { head: "Status", cell: (r) => <Status value={r.status} /> }, { head: "Duration", right: true, cell: (r) => ms(r.latency_ms) }, { head: "Started", right: true, cell: (r) => ago(r.created_at) }]} />
        <Pager meta={meta} page={page} onPage={setPage} />
      </Section>
      <Modal open={name !== null} onClose={() => setName(null)} title="New workflow" footer={<Button variant="primary" busy={create.isPending} disabled={(name ?? "").length < 2} onClick={() => create.mutate(name!)}>Create and open</Button>}><Field label="Name"><Input value={name ?? ""} onChange={(e) => setName(e.target.value)} /></Field></Modal>
    </Page>
  );
}
