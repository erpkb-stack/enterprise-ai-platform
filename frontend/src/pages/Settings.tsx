import { useState } from "react";
import { Badge, Button, Chips, Code, Field, Input, Loading, Modal, Page, Pager, Section, Select, Status, Table, Tabs, Toggle } from "@/components/ui";
import Security from "@/features/Security";
import { useAction, useCan, useGet } from "@/hooks";
import { ago, title, when } from "@/lib/utils";
import { api } from "@/services/api";

export default function Settings() {
  const can = useCan();
  const manage = can("platform.manage");
  const [tab, setTab] = useState("general");
  const { value: s } = useGet<any>("/settings");
  const items = [["general", "General"], ["security", "Security"], ["keys", "API keys"], ...(manage ? [["secrets", "Secrets"], ["webhooks", "Webhooks"]] : []), ...(can("audit.read") ? [["audit", "Audit trail"]] : [])].map(([value, label]) => ({ value, label }));
  if (!s) return <Loading />;
  return (
    <Page title="Settings" lede={`${s.organization.name}, ${s.organization.slug}`}>
      <Tabs value={tab} onChange={setTab} items={items} />
      {tab === "general" && <General s={s} manage={manage} />}{tab === "security" && <Security />}{tab === "keys" && <Keys />}{tab === "secrets" && <Secrets />}{tab === "webhooks" && <Webhooks events={s.webhook_events} />}{tab === "audit" && <Audit />}
    </Page>
  );
}
function General({ s, manage }: { s: any; manage: boolean }) {
  const [hosts, setHosts] = useState((s.settings.web_connector_hosts ?? []).join(", "));
  const [ret, setRet] = useState<Record<string, number>>(s.settings.retention_days ?? {});
  const save = useAction((b: any) => api.patch("/settings", b), { refresh: ["/settings"], done: "Saved" });
  return (
    <fieldset disabled={!manage} className="grid gap-4 lg:grid-cols-2">
      <Section title="Safety"><Toggle disabled={!manage} label="Redact personal data in agent answers" checked={s.settings.pii_redaction} onChange={(v) => save.mutate({ pii_redaction: v })} /><Toggle disabled={!manage} label="Block requests that look like prompt injection" hint="Off means they are flagged and still answered within the caller's rights" checked={s.settings.block_on_injection} onChange={(v) => save.mutate({ block_on_injection: v })} /><Field label="Require two-step sign-in for" className="mt-3" hint="Sessions without it end at their next refresh. Single sign-on accounts follow your identity provider."><Select className="w-full" value={s.settings.require_mfa ?? "off"} onChange={(e) => save.mutate({ require_mfa: e.target.value })}><option value="off">Nobody</option><option value="administrators">People who manage users or the platform</option><option value="everyone">Everyone</option></Select></Field></Section>
      <Section title="Integrations"><ul className="space-y-2.5">{Object.entries<any>(s.integrations).map(([k, v]) => <li key={k} className="flex items-start justify-between gap-4"><div><div>{{ oidc: "Single sign-on (OIDC)", object_storage: "Object storage", email: "Email", otlp: "OpenTelemetry export" }[k] ?? title(k)}</div><div className="text-xs text-ink-3">{v.active ? `Using ${v.active.toLowerCase()}. ` : ""}{v.configured ? "" : v.how}</div></div>{v.configured ? <Badge tone="good">Configured</Badge> : <Badge>Not configured</Badge>}</li>)}</ul></Section>
      <Section title="Data retention" note="Days before records are removed"><div className="grid grid-cols-2 gap-3">{Object.entries(ret).filter(([k]) => k !== "audit_events").map(([k, v]) => <Field key={k} label={k === "sql_queries" ? "SQL queries" : title(k)}><Input type="number" min={1} value={v} onChange={(e) => setRet({ ...ret, [k]: +e.target.value })} /></Field>)}</div><p className="mt-2 text-xs text-ink-3">Audit events are kept as an unbroken chain and are not removed automatically.</p><Button className="mt-3" onClick={() => save.mutate({ retention_days: ret })}>Save retention</Button></Section>
      <Section title="Authorized web sources" note="Hosts the web connector may read"><Input value={hosts} placeholder="docs.example.com, wiki.example.com" onChange={(e) => setHosts(e.target.value)} /><Button className="mt-3" onClick={() => save.mutate({ web_connector_hosts: hosts.split(",").map((h: string) => h.trim()).filter(Boolean) })}>Save sources</Button></Section>
    </fieldset>
  );
}
function Keys() {
  const { value: keys } = useGet<any[]>("/auth/api-keys");
  const { value: perms } = useGet<any[]>("/permissions");
  const can = useCan();
  const [d, setD] = useState<any>(null);
  const [made, setMade] = useState("");
  const create = useAction(() => api.post<any>("/auth/api-keys", d), { refresh: ["/auth/api-keys"], onSuccess: (k) => { setD(null); setMade(k.key); } });
  const revoke = useAction((id: string) => api.del(`/auth/api-keys/${id}`), { refresh: ["/auth/api-keys"], done: "Key revoked" });
  return (
    <Section title="Your API keys" note="For the Python SDK and other services. A key can do no more than you can." flush actions={<Button size="sm" variant="primary" onClick={() => setD({ name: "", scopes: [], expires_days: 90 })}>Create key</Button>}>
      <Table rows={keys} keyOf={(k) => k.id} empty="No keys yet." cols={[{ head: "Name", cell: (k) => k.name }, { head: "Key", cell: (k) => <span className="font-mono text-xs">{k.prefix}…</span> }, { head: "Scopes", cell: (k) => <span className="line-clamp-1 max-w-[40ch] text-xs text-ink-3">{k.scopes.join(", ") || "All of yours"}</span> }, { head: "Last used", right: true, cell: (k) => ago(k.last_used_at) }, { head: "Expires", right: true, cell: (k) => (k.revoked_at ? <Badge tone="bad">Revoked</Badge> : when(k.expires_at)) }, { head: "", right: true, cell: (k) => !k.revoked_at && <Button size="sm" variant="danger" onClick={() => revoke.mutate(k.id)}>Revoke</Button> }]} />
      <Modal wide open={!!d} onClose={() => setD(null)} title="Create API key" footer={<Button variant="primary" busy={create.isPending} disabled={!d?.name} onClick={() => create.mutate()}>Create</Button>}>{d && <><div className="grid grid-cols-2 gap-3"><Field label="Name"><Input value={d.name} onChange={(e) => setD({ ...d, name: e.target.value })} /></Field><Field label="Expires after (days)"><Input type="number" value={d.expires_days} onChange={(e) => setD({ ...d, expires_days: +e.target.value })} /></Field></div><div><span className="mb-1 block text-xs font-medium text-ink-2">Limit to (none selected means all of yours)</span><Chips options={(perms ?? []).filter((p) => can(p.code)).map((p) => ({ value: p.code, hint: p.description }))} value={d.scopes} onChange={(v) => setD({ ...d, scopes: v })} /></div></>}</Modal>
      <Modal open={!!made} onClose={() => setMade("")} title="Copy this key now" footer={<Button variant="primary" onClick={() => { navigator.clipboard.writeText(made); setMade(""); }}>Copy and close</Button>}><p className="text-ink-2">It is stored only as a hash and will not be shown again.</p><Code>{made}</Code></Modal>
    </Section>
  );
}
function Secrets() {
  const { value } = useGet<any[]>("/secrets");
  const [d, setD] = useState({ name: "", value: "" });
  const save = useAction(() => api.put("/secrets", d), { refresh: ["/secrets"], done: "Secret stored", onSuccess: () => setD({ name: "", value: "" }) });
  const del = useAction((n: string) => api.del(`/secrets/${encodeURIComponent(n)}`), { refresh: ["/secrets"], done: "Secret removed" });
  return <Section title="Secrets" note="Write only. Values are encrypted and never returned." flush><form className="flex flex-wrap gap-2 px-5 pb-3" onSubmit={(e) => { e.preventDefault(); save.mutate(); }}><Input className="w-56" placeholder="Name" value={d.name} onChange={(e) => setD({ ...d, name: e.target.value })} /><Input className="w-72" type="password" autoComplete="off" placeholder="Value" value={d.value} onChange={(e) => setD({ ...d, value: e.target.value })} /><Button type="submit" disabled={!d.name || !d.value} busy={save.isPending}>Store</Button></form><Table rows={value} keyOf={(x) => x.id} empty="No secrets stored." cols={[{ head: "Name", cell: (x) => <span className="font-mono text-xs">{x.name}</span> }, { head: "Stored", right: true, cell: (x) => ago(x.created_at) }, { head: "", right: true, cell: (x) => <Button size="sm" variant="danger" onClick={() => del.mutate(x.name)}>Remove</Button> }]} /></Section>;
}
function Webhooks({ events }: { events: string[] }) {
  const { value } = useGet<any[]>("/webhooks");
  const [d, setD] = useState<{ url: string; events: string[] }>({ url: "", events: [] });
  const [secret, setSecret] = useState("");
  const save = useAction(() => api.post<any>("/webhooks", d), { refresh: ["/webhooks"], onSuccess: (w) => { setSecret(w.signing_secret); setD({ url: "", events: [] }); } });
  const del = useAction((id: string) => api.del(`/webhooks/${id}`), { refresh: ["/webhooks"], done: "Webhook removed" });
  return <Section title="Webhooks" note="Signed with HMAC SHA-256 and retried with backoff." flush><div className="space-y-2 px-5 pb-4"><Input placeholder="https://…" value={d.url} onChange={(e) => setD({ ...d, url: e.target.value })} /><Chips options={events.map((e) => ({ value: e }))} value={d.events} onChange={(v) => setD({ ...d, events: v })} /><Button disabled={!d.url || !d.events.length} busy={save.isPending} onClick={() => save.mutate()}>Add webhook</Button></div><Table rows={value} keyOf={(x) => x.id} empty="No webhooks." cols={[{ head: "URL", cell: (x) => <span className="break-all font-mono text-xs">{x.url}</span> }, { head: "Events", cell: (x) => <span className="text-xs text-ink-3">{x.events.join(", ")}</span> }, { head: "Recent deliveries", cell: (x) => <span className="flex flex-wrap gap-1">{x.deliveries.map((y: any) => <Status key={y.id} value={y.status} label={String(y.response_code ?? y.status)} />)}</span> }, { head: "", right: true, cell: (x) => <Button size="sm" variant="danger" onClick={() => del.mutate(x.id)}>Remove</Button> }]} /><Modal open={!!secret} onClose={() => setSecret("")} title="Signing secret"><p className="text-ink-2">Shown once. Use it to verify X-EIAOP-Signature.</p><Code>{secret}</Code></Modal></Section>;
}
function Audit() {
  const [page, setPage] = useState(1);
  const [action, setAction] = useState("");
  const { value, meta } = useGet<any[]>(`/audit?page=${page}&action=${encodeURIComponent(action)}`);
  const verify = useAction(() => api.get<any>("/audit/verify"));
  const v = verify.data?.data;
  return <Section title="Audit trail" note="Append only. Each event includes the hash of the one before it." flush actions={<><Input aria-label="Filter by action" className="w-44" placeholder="Action, e.g. tool." value={action} onChange={(e) => { setAction(e.target.value); setPage(1); }} /><Button size="sm" busy={verify.isPending} onClick={() => verify.mutate()}>Verify chain</Button>{v && <Badge tone={v.intact ? "good" : "bad"}>{v.intact ? `Intact, ${v.checked} events` : `Broken at event ${v.broken_at}`}</Badge>}</>}><Table dense rows={value} keyOf={(x) => x.id} cols={[{ head: "#", cell: (x) => <span className="tnum text-ink-3">{x.seq}</span> }, { head: "When", cell: (x) => when(x.occurred_at) }, { head: "Who", cell: (x) => x.actor_email }, { head: "Action", cell: (x) => <span className="font-mono text-xs">{x.action}</span> }, { head: "Outcome", cell: (x) => (x.outcome === "success" ? <Status value="ok" label="Success" /> : <Status value={x.outcome === "denied" ? "denied" : "failed"} />) }, { head: "Details", cell: (x) => <span className="line-clamp-1 max-w-[48ch] font-mono text-[11px] text-ink-3" title={JSON.stringify(x.details)}>{JSON.stringify(x.details)}</span> }]} /><Pager meta={meta} page={page} onPage={setPage} /></Section>;
}
