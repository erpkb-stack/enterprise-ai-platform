import { Plus, Trash2 } from "lucide-react";
import { useState } from "react";
import { Badge, Button, Empty, ErrorNote, Field, Input, Loading, Modal, Page, Panel, Section, Select, Table, Toggle, type Tone } from "@/components/ui";
import { useAction, useCan, useGet } from "@/hooks";
import { cn, compact, num, title, usd } from "@/lib/utils";
import { api } from "@/services/api";
import type { Agent, Budget } from "@/types";

const day = (v: string) => new Date(`${v}T00:00:00`).toLocaleDateString(undefined, { day: "numeric", month: "long" });
const state = (b: Budget): [Tone, string] => !b.enabled ? ["plain", "Off"] : b.usage.percent >= 100 ? ["bad", b.mode === "block" ? "Used up, blocking" : "Over its limit"] : b.usage.percent >= b.warn_percent ? ["warn", "Nearly used"] : ["good", "Within limit"];
const limits = (b: Budget) => [b.limit_usd != null && { label: "Spend", used: b.usage.cost_usd, held: b.usage.reserved_usd, limit: b.limit_usd, show: usd }, b.limit_tokens != null && { label: "Tokens", used: b.usage.tokens, held: b.usage.reserved_tokens, limit: b.limit_tokens, show: (v: number) => compact(v) }].filter(Boolean) as { label: string; used: number; held: number; limit: number; show: (v: number) => string }[];

export default function Budgets() {
  const can = useCan();
  const manage = can("budgets.manage");
  const { value: rows, error } = useGet<Budget[]>("/budgets", { refetchInterval: 10000 });
  const [edit, setEdit] = useState<any>(null);
  const [past, setPast] = useState<Budget | null>(null);
  if (error) return <Page title="Budgets"><ErrorNote error={error} /></Page>;
  if (!rows) return <Loading />;
  const blank = { name: "", scope: "organization", scope_id: null, period: "month", limit_usd: null, limit_tokens: null, mode: "block", warn_percent: 80, unpriced: "allow", enabled: true };
  return (
    <Page title="Budgets" lede="Limits on what models may spend. Work in progress is counted, so a limit holds even when many requests run at once." actions={manage && <Button variant="primary" onClick={() => setEdit(blank)}><Plus className="size-4" />New budget</Button>}>
      {!rows.length ? <Panel><Empty>No limits are set. Spending is recorded but nothing stops it.</Empty></Panel> : (
        <div className="grid gap-4 lg:grid-cols-2">
          {rows.map((b) => {
            const [tone, label] = state(b);
            return (
              <Section key={b.id} title={b.name} note={`${b.subject}, per ${b.period}`} actions={<Badge tone={tone}>{label}</Badge>}>
                <div className="space-y-3">{limits(b).map((l) => {
                  const p = Math.min(100, (l.used / l.limit) * 100), h = Math.min(100 - p, (l.held / l.limit) * 100);
                  return (
                    <div key={l.label}>
                      <div className="tnum mb-1 flex items-baseline justify-between gap-3"><span><span className="text-lg font-semibold">{l.show(l.used)}</span> <span className="text-ink-3">of {l.show(l.limit)}{l.label === "Tokens" && " tokens"}</span></span><span className="text-xs text-ink-3">{num((l.used / l.limit) * 100, 1)}%</span></div>
                      <div role="meter" aria-label={`${b.name} ${l.label}`} aria-valuenow={Math.round(p)} aria-valuemin={0} aria-valuemax={100} className="flex h-2 overflow-hidden rounded-full bg-hover"><span className={cn(tone === "bad" ? "bg-bad" : tone === "warn" ? "bg-warn" : "bg-accent")} style={{ width: `${p}%` }} /><span className="bg-accent/30" style={{ width: `${h}%` }} /></div>
                    </div>
                  );
                })}</div>
                <p className="tnum mt-3 text-xs text-ink-3">{num(b.usage.requests)} requests, {num(b.usage.blocked_requests)} refused.{b.usage.unpriced_requests > 0 && ` ${num(b.usage.unpriced_requests)} used a model without a price, so their cost is unknown.`} Resets {day(b.usage.resets_on)} (UTC).</p>
                <div className="mt-3 flex gap-2"><Button size="sm" onClick={() => setPast(b)}>Past periods</Button>{manage && <Button size="sm" onClick={() => setEdit(b)}>Edit</Button>}</div>
              </Section>
            );
          })}
        </div>
      )}
      {edit && <Editor b={edit} onClose={() => setEdit(null)} />}
      <History b={past} onClose={() => setPast(null)} />
    </Page>
  );
}
function History({ b, onClose }: { b: Budget | null; onClose: () => void }) {
  const { value } = useGet<any[]>(b ? `/budgets/${b.id}/history` : null);
  return <Modal wide open={!!b} onClose={onClose} title={b ? `${b.name}, past periods` : ""}><Table dense rows={value} keyOf={(r) => r.id} cols={[{ head: "From", cell: (r) => day(r.period_start) }, { head: "Spend", right: true, cell: (r) => usd(r.cost_usd) }, { head: "Tokens", right: true, cell: (r) => num(r.tokens) }, { head: "Requests", right: true, cell: (r) => num(r.requests) }, { head: "Refused", right: true, cell: (r) => num(r.blocked_requests) }]} /></Modal>;
}
function Editor({ b, onClose }: { b: any; onClose: () => void }) {
  const [d, setD] = useState<any>(b);
  const [sure, setSure] = useState(false);
  const { value: users } = useGet<any[]>(d.scope === "user" ? "/users?page_size=100" : null);
  const { value: teams } = useGet<any[]>(d.scope === "team" ? "/teams" : null);
  const { value: agents } = useGet<Agent[]>(d.scope === "agent" ? "/agents" : null);
  const body = { name: d.name, scope: d.scope, scope_id: d.scope === "organization" ? null : d.scope_id, period: d.period, limit_usd: d.limit_usd || null, limit_tokens: d.limit_tokens || null, mode: d.mode, warn_percent: d.warn_percent, unpriced: d.unpriced, enabled: d.enabled };
  const save = useAction(() => (d.id ? api.put(`/budgets/${d.id}`, body) : api.post("/budgets", body)), { refresh: ["/budgets"], done: "Budget saved", onSuccess: onClose });
  const del = useAction(() => api.del(`/budgets/${d.id}`), { refresh: ["/budgets"], done: "Budget deleted", onSuccess: onClose });
  const subjects = ({ user: users, team: teams, agent: agents } as any)[d.scope] as { id: string; name: string }[] | undefined;
  const numeric = (k: string, step: string) => ({ type: "number", min: 0, step, value: d[k] ?? "", placeholder: "No limit", onChange: (e: any) => setD({ ...d, [k]: e.target.value ? +e.target.value : null }) });
  const ready = d.name.length > 1 && (body.limit_usd || body.limit_tokens) && (d.scope === "organization" || d.scope_id);
  return (
    <Modal open onClose={onClose} title={d.id ? b.name : "New budget"} footer={<>{d.id && <Button variant="danger" busy={del.isPending} onClick={() => (sure ? del.mutate() : setSure(true))}><Trash2 className="size-4" />{sure ? "Delete this limit and its history" : "Delete"}</Button>}<Button variant="primary" busy={save.isPending} disabled={!ready} onClick={() => save.mutate()}>Save</Button></>}>
      <Field label="Name"><Input value={d.name} onChange={(e) => setD({ ...d, name: e.target.value })} /></Field>
      <div className="grid grid-cols-2 gap-3">
        <Field label="For"><Select className="w-full" value={d.scope} onChange={(e) => setD({ ...d, scope: e.target.value, scope_id: null })}>{["organization", "team", "user", "agent"].map((x) => <option key={x} value={x}>{{ organization: "Whole organization", team: "A team", user: "A person", agent: "An agent" }[x]}</option>)}</Select></Field>
        <Field label="Resets every"><Select className="w-full" value={d.period} onChange={(e) => setD({ ...d, period: e.target.value })}><option value="month">Month</option><option value="day">Day</option></Select></Field>
        {d.scope !== "organization" && <Field label={title(d.scope)} className="col-span-2"><Select className="w-full" value={d.scope_id ?? ""} onChange={(e) => setD({ ...d, scope_id: e.target.value || null })}><option value="">Choose</option>{subjects?.map((x) => <option key={x.id} value={x.id}>{x.name}</option>)}</Select></Field>}
        <Field label="Spend limit (US dollars)"><Input {...numeric("limit_usd", "0.01")} /></Field>
        <Field label="Token limit" hint="Also covers local models, which have no price"><Input {...numeric("limit_tokens", "1")} /></Field>
        <Field label="When it runs out"><Select className="w-full" value={d.mode} onChange={(e) => setD({ ...d, mode: e.target.value })}><option value="block">Refuse new requests</option><option value="warn">Alert only</option></Select></Field>
        <Field label="Alert at (percent)"><Input type="number" min={1} max={99} value={d.warn_percent} onChange={(e) => setD({ ...d, warn_percent: +e.target.value })} /></Field>
      </div>
      {body.limit_usd && d.mode === "block" && <Toggle label="Refuse models without a price" hint="Their cost cannot be counted toward a dollar limit. Leave off if those are your local models." checked={d.unpriced === "block"} onChange={(v) => setD({ ...d, unpriced: v ? "block" : "allow" })} />}
      <Toggle label="On" checked={d.enabled} onChange={(v) => setD({ ...d, enabled: v })} />
    </Modal>
  );
}
