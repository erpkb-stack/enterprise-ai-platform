import { Plug, Plus } from "lucide-react";
import { useState } from "react";
import { Badge, Button, Code, Empty, Field, Input, KV, Loading, Modal, Page, Panel, Select, Status, Toggle } from "@/components/ui";
import { useAction, useCan, useGet } from "@/hooks";
import { when } from "@/lib/utils";
import { api } from "@/services/api";
import type { McpServer } from "@/types";

export default function McpServers() {
  const can = useCan();
  const manage = can("mcp.manage");
  const { value: rows } = useGet<McpServer[]>("/mcp-servers");
  const [open, setOpen] = useState(false);
  const [f, setF] = useState({ name: "", url: "", description: "", auth_type: "none", token: "" });
  const [res, setRes] = useState<{ uri: string; content: string } | null>(null);
  const R = ["/mcp-servers", "/tools"];
  const create = useAction(() => api.post("/mcp-servers", { ...f, token: f.token || null }), { refresh: R, done: "Server registered. Connect it to discover its tools.", onSuccess: () => setOpen(false) });
  const connect = useAction((id: string) => api.post<any>(`/mcp-servers/${id}/connect`), { refresh: R, done: (d) => `Connected. ${d.tools.length} tools discovered.` });
  const toggle = useAction((v: { id: string; enabled: boolean }) => api.patch(`/mcp-servers/${v.id}`, { enabled: v.enabled }), { refresh: R });
  const del = useAction((id: string) => api.del(`/mcp-servers/${id}`), { refresh: R, done: "Server removed" });
  const read = useAction((v: { id: string; uri: string }) => api.get<any>(`/mcp-servers/${v.id}/resource?uri=${encodeURIComponent(v.uri)}`), { onSuccess: setRes });
  const up = (k: keyof typeof f) => ({ value: f[k], onChange: (e: any) => setF({ ...f, [k]: e.target.value }) });
  return (
    <Page title="MCP servers" lede="Connect systems that speak the Model Context Protocol. Discovered tools go through the same permission, approval and audit path as every other tool." actions={manage && <Button variant="primary" onClick={() => setOpen(true)}><Plus className="size-4" />Register server</Button>}>
      {!rows ? <Loading /> : !rows.length ? <Panel><Empty>No MCP servers yet. Register one to discover its tools.</Empty></Panel> : (
        <div className="space-y-4">{rows.map((s) => (
          <Panel key={s.id} className="p-5">
            <div className="flex flex-wrap items-start gap-3"><div className="min-w-0 flex-1"><h2 className="text-base font-semibold">{s.name}</h2><p className="text-ink-2">{s.description}</p></div><Status value={s.status} />{manage && <><Button size="sm" busy={connect.isPending && connect.variables === s.id} onClick={() => connect.mutate(s.id)}><Plug className="size-3.5" />{s.status === "connected" ? "Reconnect" : "Connect"}</Button><Button size="sm" variant="danger" onClick={() => del.mutate(s.id)}>Remove</Button></>}</div>
            {s.status === "error" && <p className="mt-2 text-bad">{s.status_detail}</p>}
            <div className="mt-4 grid gap-6 lg:grid-cols-[300px_1fr]">
              <div className="space-y-2"><KV items={[["Endpoint", <span className="break-all font-mono text-xs">{s.url}</span>], ["Authentication", s.auth_type], ["Server", s.server_info?.name ? `${s.server_info.name} ${s.server_info.version}` : "–"], ["Protocol", s.server_info?.protocol ?? "–"], ["Last connected", when(s.last_connected_at)]]} />{manage && <Toggle label="Available to agents" checked={s.enabled} onChange={(enabled) => toggle.mutate({ id: s.id, enabled })} />}</div>
              <div className="min-w-0 space-y-4">
                <div><div className="mb-1 text-xs font-medium text-ink-2">Tools</div>{s.tools.length ? <ul className="divide-y divide-line rounded-lg border border-line">{s.tools.map((t) => <li key={t.id} className="flex flex-wrap items-center gap-2 px-3 py-2"><span className="font-mono text-xs">{t.config.remote_name}</span><span className="min-w-0 flex-1 truncate text-xs text-ink-3">{t.description}</span>{t.config.quarantined?.length ? <Badge tone="bad">Quarantined</Badge> : t.requires_approval ? <Badge tone="warn">Asks first</Badge> : <Badge>Read only</Badge>}</li>)}</ul> : <p className="text-xs text-ink-3">None discovered.</p>}</div>
                {s.resources.length > 0 && <div><div className="mb-1 text-xs font-medium text-ink-2">Resources</div>{s.resources.map((r) => <button type="button" key={r.uri} onClick={() => read.mutate({ id: s.id, uri: r.uri })} className="mr-2 font-mono text-xs text-accent hover:underline">{r.uri}</button>)}</div>}
                {s.prompts.length > 0 && <div><div className="mb-1 text-xs font-medium text-ink-2">Prompts</div>{s.prompts.map((p) => <span key={p.name} className="mr-3 text-xs"><span className="font-mono">{p.name}</span>({p.arguments.join(", ")})</span>)}</div>}
              </div>
            </div>
          </Panel>))}
        </div>
      )}
      <Modal open={open} onClose={() => setOpen(false)} title="Register MCP server" footer={<Button variant="primary" busy={create.isPending} disabled={!f.name || !f.url} onClick={() => create.mutate()}>Register</Button>}>
        <Field label="Name"><Input {...up("name")} /></Field><Field label="Streamable HTTP URL" hint="Servers started from a command line are not accepted."><Input placeholder="https://…/mcp" {...up("url")} /></Field><Field label="Description"><Input {...up("description")} /></Field>
        <Field label="Authentication"><Select {...up("auth_type")}><option value="none">None</option><option value="bearer">Bearer token</option></Select></Field>{f.auth_type === "bearer" && <Field label="Token" hint="Encrypted. It cannot be read back."><Input type="password" autoComplete="off" {...up("token")} /></Field>}
      </Modal>
      <Modal wide open={!!res} onClose={() => setRes(null)} title={res?.uri ?? ""}><Code>{res && tryJson(res.content)}</Code></Modal>
    </Page>
  );
}
const tryJson = (s: string) => { try { return JSON.stringify(JSON.parse(s), null, 2); } catch { return s; } };
