import { useState } from "react";
import { Link } from "react-router-dom";
import { Badge, Button, Code, Empty, Input, Loading, Page, Panel, Section, Status, Table, Tabs } from "@/components/ui";
import { useAction, useCan, useGet } from "@/hooks";
import { ago, title } from "@/lib/utils";
import { api } from "@/services/api";
import type { Approval } from "@/types";

export default function Approvals() {
  const [tab, setTab] = useState("pending");
  const { value: rows, isLoading } = useGet<Approval[]>(`/approvals?status=${tab}`, { refetchInterval: 5000 });
  return (
    <Page title="Approvals" lede="Actions that change something wait here for a person. Work resumes exactly where it paused.">
      <Tabs value={tab} onChange={setTab} items={["pending", "approved", "rejected"].map((v) => ({ value: v, label: title(v) }))} />
      {isLoading || !rows ? <Loading /> : tab !== "pending" ? (
        <Section flush><Table rows={rows} keyOf={(r) => r.id} empty={`Nothing ${tab} yet.`} cols={[{ head: "Request", cell: (r) => r.title }, { head: "From", cell: (r) => r.requester ?? "–" }, { head: "Decision", cell: (r) => <Status value={r.status} /> }, { head: "Comment", cell: (r) => r.comment || "–" }, { head: "When", right: true, cell: (r) => ago(r.created_at) }]} /></Section>
      ) : !rows.length ? <Panel><Empty>Nothing is waiting for you.</Empty></Panel> : <div className="grid gap-4 lg:grid-cols-2">{rows.map((a) => <Card key={a.id} a={a} />)}</div>}
    </Page>
  );
}
function Card({ a }: { a: Approval }) {
  const can = useCan();
  const [comment, setComment] = useState("");
  const decide = useAction((approved: boolean) => api.post(`/approvals/${a.id}/decide`, { approved, comment }), { refresh: ["/approvals", "/executions", "/workflow-executions"], done: "Decision recorded" });
  return (
    <Panel className="p-5">
      <div className="flex items-start justify-between gap-3"><h2 className="text-base font-semibold">{a.title}</h2><Badge tone={a.payload.risk === "high" ? "bad" : "warn"}>{a.payload.risk ? `${title(a.payload.risk)} risk` : "Review"}</Badge></div>
      <p className="mb-3 text-xs text-ink-3">{a.requester} asked {ago(a.created_at)}{a.workflow_execution_id && ", inside a workflow"}. <Link to="/workflows" className="text-accent hover:underline">Workflows</Link></p>
      <Code className="max-h-56 overflow-y-auto">{a.withheld ? "Restricted: shown only to the requester and to people who can approve it." : a.payload.message ?? JSON.stringify(a.payload.arguments, null, 2)}</Code>
      {can("approvals.decide") ? <div className="mt-3 flex flex-wrap gap-2"><Input className="min-w-40 flex-1" placeholder="Comment for the record" value={comment} onChange={(e) => setComment(e.target.value)} /><Button busy={decide.isPending} onClick={() => decide.mutate(false)}>Reject</Button><Button variant="primary" busy={decide.isPending} onClick={() => decide.mutate(true)}>Approve</Button></div> : <p className="mt-3 text-xs text-ink-3">You can view this but not decide it.</p>}
    </Panel>
  );
}
