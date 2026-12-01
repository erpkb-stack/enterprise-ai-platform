import { Plus } from "lucide-react";
import { useState } from "react";
import { Badge, Button, Code, Field, Input, Modal, Page, Pager, Section, Select, Status, Table, Tabs, Textarea, Toggle } from "@/components/ui";
import { showError, useAction, useCan, useGet } from "@/hooks";
import { ago, ms, num, pct, title } from "@/lib/utils";
import { api } from "@/services/api";
import type { Tool } from "@/types";

const TEMPLATES: Record<string, string> = {
  rest: '{\n  "url": "https://api.example.com/items/{id}",\n  "method": "GET",\n  "auth_secret": ""\n}', graphql: '{\n  "url": "https://api.example.com/graphql",\n  "query": "query($id: ID!) { item(id: $id) { name } }"\n}',
  sql: '{\n  "data_source": "Commerce warehouse",\n  "query": "SELECT name, category FROM products WHERE category = :category"\n}', search: '{\n  "url": "https://search.example.com/api",\n  "query_param": "q",\n  "results_path": "results",\n  "fields": {"title": "title", "url": "url"}\n}', filesystem: "{}",
};
export default function Tools() {
  const can = useCan();
  const write = can("tools.write");
  const [tab, setTab] = useState("registry");
  const [page, setPage] = useState(1);
  const [sel, setSel] = useState<Tool | null>(null);
  const [args, setArgs] = useState("{}");
  const [result, setResult] = useState<any>(null);
  const [draft, setDraft] = useState<any>(null);
  const { value: tools } = useGet<Tool[]>("/tools");
  const { value: hist, meta } = useGet<any[]>(tab === "history" ? `/tool-executions?page=${page}` : null);
  const patch = useAction((v: { id: string; body: any }) => api.patch<Tool>(`/tools/${v.id}`, v.body), { refresh: ["/tools"], onSuccess: (t) => setSel((s) => (s ? { ...s, ...t } : s)) });
  const run = useAction((v: any) => api.post<any>(`/tools/${sel!.id}/execute`, { arguments: v }), { refresh: ["/tools", "/tool-executions"], onSuccess: setResult });
  const del = useAction((id: string) => api.del(`/tools/${id}`), { refresh: ["/tools"], done: "Tool deleted", onSuccess: () => setSel(null) });
  const create = useAction(() => api.post("/tools", { ...draft, config: JSON.parse(draft.config), input_schema: JSON.parse(draft.input_schema), keywords: draft.keywords.split(",").map((k: string) => k.trim()).filter(Boolean) }), { refresh: ["/tools"], done: "Tool registered", onSuccess: () => setDraft(null) });
  const open = (t: Tool) => { setSel(t); setResult(null); setArgs(JSON.stringify(Object.fromEntries(Object.entries<any>(t.input_schema?.properties ?? {}).map(([k, p]) => [k, p.type === "integer" ? 24 : ""])), null, 2)); };
  const parse = (f: () => void) => { try { f(); } catch { showError(new Error("That is not valid JSON")); } };
  return (
    <Page title="Tools" lede="Every call passes the same gate: allow-list, permission, schema, approval, timeout, injection scan, audit." actions={write && <Button variant="primary" onClick={() => setDraft({ name: "", description: "", kind: "rest", config: TEMPLATES.rest, input_schema: '{\n  "type": "object",\n  "properties": {"id": {"type": "string"}},\n  "required": ["id"]\n}', risk: "low", requires_approval: false, keywords: "" })}><Plus className="size-4" />Register tool</Button>}>
      <Tabs value={tab} onChange={setTab} items={[{ value: "registry", label: "Registry" }, { value: "history", label: "Executions" }]} />
      {tab === "registry" ? (
        <Section flush><Table rows={tools} keyOf={(t) => t.id} onRow={open} cols={[
          { head: "Tool", cell: (t) => <div><span className="font-mono text-[12.5px] font-medium">{t.name}</span><div className="line-clamp-1 max-w-[60ch] text-xs text-ink-3">{t.description}</div></div> },
          { head: "Kind", cell: (t) => (t.server ? `MCP, ${t.server}` : title(t.kind)) }, { head: "Risk", cell: (t) => <span className="flex gap-1"><Badge tone={t.risk === "high" ? "bad" : t.risk === "medium" ? "warn" : "plain"}>{title(t.risk)}</Badge>{t.requires_approval && <Badge tone="warn">Asks first</Badge>}{!t.enabled && <Badge>Off</Badge>}{!t.permitted && <Badge tone="bad">No permission</Badge>}</span> },
          { head: "Calls", right: true, cell: (t) => num(t.stats?.calls ?? 0) }, { head: "Success", right: true, cell: (t) => pct(t.stats?.success_rate) }, { head: "Median", right: true, cell: (t) => ms(t.stats?.p50_ms) }]} /></Section>
      ) : (
        <Section flush><Table rows={hist} keyOf={(r) => r.id} empty="No tool has run yet." cols={[{ head: "Tool", cell: (r) => <span className="font-mono text-xs">{r.tool_name}</span> }, { head: "Arguments", cell: (r) => <span className="line-clamp-1 max-w-[40ch] font-mono text-xs text-ink-3">{JSON.stringify(r.arguments)}</span> }, { head: "Status", cell: (r) => <span className="flex gap-1"><Status value={r.status} />{r.injection_flags.length > 0 && <Badge tone="bad">Injection flagged</Badge>}</span> }, { head: "Latency", right: true, cell: (r) => ms(r.latency_ms) }, { head: "When", right: true, cell: (r) => ago(r.created_at) }]} /><Pager meta={meta} page={page} onPage={setPage} /></Section>
      )}
      <Modal wide open={!!sel} onClose={() => setSel(null)} title={sel?.name ?? ""} footer={sel && <>{write && !["builtin", "mcp"].includes(sel.kind) && <Button variant="danger" onClick={() => del.mutate(sel.id)}>Delete</Button>}<Button variant="primary" busy={run.isPending} disabled={!sel.enabled || !sel.permitted} onClick={() => parse(() => run.mutate(JSON.parse(args)))}>Run tool</Button></>}>
        {sel && <>
          <p className="text-ink-2">{sel.description}</p>
          {write && <div className="grid gap-x-8 sm:grid-cols-2"><Toggle label="Enabled" checked={sel.enabled} onChange={(v) => patch.mutate({ id: sel.id, body: { enabled: v } })} /><Toggle label="Ask a person first" checked={sel.requires_approval} onChange={(v) => patch.mutate({ id: sel.id, body: { requires_approval: v } })} /></div>}
          <p className="text-xs text-ink-3">Needs <span className="font-mono">{sel.permission_code}</span>. Stops after {sel.timeout_s} seconds.</p>
          <details className="text-xs"><summary className="cursor-pointer text-ink-2">Input schema{Object.keys(sel.config).length ? " and configuration" : ""}</summary><Code className="mt-2">{JSON.stringify(sel.input_schema, null, 2)}{Object.keys(sel.config).length ? `\n\n${JSON.stringify(sel.config, null, 2)}` : ""}</Code></details>
          <Field label="Arguments"><Textarea rows={4} className="font-mono text-xs" value={args} onChange={(e) => setArgs(e.target.value)} /></Field>
          {result && <div><div className="mb-1 flex items-center gap-2"><Status value={result.ok ? "ok" : "failed"} /><span className="tnum text-xs text-ink-3">{ms(result.latency_ms)}</span>{result.flags.map((f: string) => <Badge key={f} tone="bad">{title(f)}</Badge>)}</div><Code className="max-h-72 overflow-y-auto">{result.ok ? JSON.stringify(result.data, null, 2) : result.text}</Code></div>}
        </>}
      </Modal>
      <Modal wide open={!!draft} onClose={() => setDraft(null)} title="Register tool" footer={<Button variant="primary" busy={create.isPending} onClick={() => parse(() => { JSON.parse(draft.config); JSON.parse(draft.input_schema); create.mutate(); })}>Register</Button>}>
        {draft && <>
          <div className="grid grid-cols-2 gap-3"><Field label="Name" hint="Lower case with underscores"><Input value={draft.name} onChange={(e) => setDraft({ ...draft, name: e.target.value })} /></Field><Field label="Adapter"><Select value={draft.kind} onChange={(e) => setDraft({ ...draft, kind: e.target.value, config: TEMPLATES[e.target.value] })}>{Object.keys(TEMPLATES).map((k) => <option key={k} value={k}>{title(k)}</option>)}</Select></Field></div>
          <Field label="Description" hint="Agents choose tools by this text."><Input value={draft.description} onChange={(e) => setDraft({ ...draft, description: e.target.value })} /></Field><Field label="Keywords, separated by commas"><Input value={draft.keywords} onChange={(e) => setDraft({ ...draft, keywords: e.target.value })} /></Field>
          <div className="grid grid-cols-2 gap-3"><Field label="Configuration"><Textarea rows={7} className="font-mono text-xs" value={draft.config} onChange={(e) => setDraft({ ...draft, config: e.target.value })} /></Field><Field label="Input schema"><Textarea rows={7} className="font-mono text-xs" value={draft.input_schema} onChange={(e) => setDraft({ ...draft, input_schema: e.target.value })} /></Field></div>
          <div className="grid grid-cols-2 gap-8"><Field label="Risk"><Select value={draft.risk} onChange={(e) => setDraft({ ...draft, risk: e.target.value })}><option value="low">Low</option><option value="medium">Medium</option><option value="high">High</option></Select></Field><Toggle label="Ask a person first" checked={draft.requires_approval} onChange={(v) => setDraft({ ...draft, requires_approval: v })} /></div>
        </>}
      </Modal>
    </Page>
  );
}
