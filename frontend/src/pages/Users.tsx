import { Plus, Trash2 } from "lucide-react";
import { useState } from "react";
import { Badge, Button, Chips, Field, Input, Loading, Modal, Page, Section, Table, Tabs } from "@/components/ui";
import { useAction, useGet } from "@/hooks";
import { ago, num } from "@/lib/utils";
import { api } from "@/services/api";

export default function Users() {
  const [tab, setTab] = useState("users");
  const { value: users, error } = useGet<any[]>("/users?page_size=100");
  const { value: roles } = useGet<any[]>("/roles");
  const { value: teams } = useGet<any[]>("/teams");
  const { value: perms } = useGet<any[]>("/permissions");
  const [u, setU] = useState<any>(null);
  const [r, setR] = useState<any>(null);
  const [t, setT] = useState<any>(null);
  const R = ["/users", "/roles", "/teams"];
  const saveU = useAction(() => (u.id ? api.patch(`/users/${u.id}`, { name: u.name, role_ids: u.role_ids, is_active: u.is_active }) : api.post("/users", u)), { refresh: R, done: "Saved", onSuccess: () => setU(null) });
  const saveR = useAction(() => api.post("/roles", r), { refresh: R, done: "Role created", onSuccess: () => setR(null) });
  const delR = useAction((id: string) => api.del(`/roles/${id}`), { refresh: R });
  const saveT = useAction(() => api.post("/teams", t), { refresh: R, done: "Team created", onSuccess: () => setT(null) });
  const delT = useAction((id: string) => api.del(`/teams/${id}`), { refresh: R });
  if (error) return <Page title="Users and roles"><p className="text-ink-2">{error.message}</p></Page>;
  if (!users || !roles) return <Loading />;
  const add = { users: () => setU({ email: "", name: "", password: "", role_ids: [roles.find((x) => x.name === "Viewer")?.id] }), roles: () => setR({ name: "", description: "", permissions: [] }), teams: () => setT({ name: "", description: "", member_ids: [] }) }[tab]!;
  return (
    <Page title="Users and roles" lede="Roles grant permissions. Nobody can grant a permission they do not hold." actions={<Button variant="primary" onClick={add}><Plus className="size-4" />{{ users: "Add user", roles: "New role", teams: "New team" }[tab]}</Button>}>
      <Tabs value={tab} onChange={setTab} items={[{ value: "users", label: `Users (${users.length})` }, { value: "roles", label: "Roles" }, { value: "teams", label: "Teams" }]} />
      {tab === "users" && <Section flush><Table rows={users} keyOf={(x) => x.id} onRow={(x) => setU({ ...x, role_ids: x.roles.map((y: any) => y.id) })} cols={[{ head: "Name", cell: (x) => <div><span className="font-medium">{x.name}</span><div className="text-xs text-ink-3">{x.email}</div></div> }, { head: "Roles", cell: (x) => x.roles.map((y: any) => y.name).join(", ") }, { head: "Sign-in", cell: (x) => (x.sso ? "Single sign-on" : "Password") }, { head: "", cell: (x) => (!x.is_active ? <Badge tone="bad">Deactivated</Badge> : null) }, { head: "Last signed in", right: true, cell: (x) => ago(x.last_login_at) }]} /></Section>}
      {tab === "roles" && <div className="grid gap-4 md:grid-cols-2">{roles.map((x) => <Section key={x.id} title={x.name} note={x.description} actions={<><Badge>{num(x.users)} users</Badge>{!x.is_system && <Button variant="danger" size="icon" aria-label={`Delete ${x.name}`} onClick={() => delR.mutate(x.id)}><Trash2 className="size-3.5" /></Button>}</>}><p className="font-mono text-[11.5px] leading-5 text-ink-2">{x.permissions.join("  ")}</p></Section>)}</div>}
      {tab === "teams" && <Section flush><Table rows={teams} keyOf={(x) => x.id} empty="No teams yet." cols={[{ head: "Team", cell: (x) => <span className="font-medium">{x.name}</span> }, { head: "Members", cell: (x) => x.members.map((m: any) => m.name).join(", ") || "–" }, { head: "", right: true, cell: (x) => <Button variant="danger" size="icon" aria-label={`Delete ${x.name}`} onClick={() => delT.mutate(x.id)}><Trash2 className="size-3.5" /></Button> }]} /></Section>}
      <Modal open={!!u} onClose={() => setU(null)} title={u?.id ? u.name : "Add user"} footer={<>{u?.id && <Button variant="danger" onClick={() => setU({ ...u, is_active: !u.is_active })}>{u.is_active ? "Deactivate on save" : "Reactivate on save"}</Button>}<Button variant="primary" busy={saveU.isPending} onClick={() => saveU.mutate()}>Save</Button></>}>{u && <><Field label="Name"><Input value={u.name} onChange={(e) => setU({ ...u, name: e.target.value })} /></Field>{!u.id && <><Field label="Email"><Input type="email" value={u.email} onChange={(e) => setU({ ...u, email: e.target.value })} /></Field><Field label="Temporary password" hint="At least 12 characters with three kinds of character"><Input type="password" autoComplete="new-password" value={u.password} onChange={(e) => setU({ ...u, password: e.target.value })} /></Field></>}<div><span className="mb-1 block text-xs font-medium text-ink-2">Roles</span><Chips options={roles.map((x) => ({ value: x.id, label: x.name, hint: x.description }))} value={u.role_ids} onChange={(v) => setU({ ...u, role_ids: v })} /></div></>}</Modal>
      <Modal wide open={!!r} onClose={() => setR(null)} title="New role" footer={<Button variant="primary" busy={saveR.isPending} onClick={() => saveR.mutate()}>Create</Button>}>{r && <><Field label="Name"><Input value={r.name} onChange={(e) => setR({ ...r, name: e.target.value })} /></Field><Field label="Description"><Input value={r.description} onChange={(e) => setR({ ...r, description: e.target.value })} /></Field><Chips options={(perms ?? []).map((x) => ({ value: x.code, hint: x.description }))} value={r.permissions} onChange={(v) => setR({ ...r, permissions: v })} /></>}</Modal>
      <Modal open={!!t} onClose={() => setT(null)} title="New team" footer={<Button variant="primary" busy={saveT.isPending} onClick={() => saveT.mutate()}>Create</Button>}>{t && <><Field label="Name"><Input value={t.name} onChange={(e) => setT({ ...t, name: e.target.value })} /></Field><Chips options={users.map((x) => ({ value: x.id, label: x.name }))} value={t.member_ids} onChange={(v) => setT({ ...t, member_ids: v })} /></>}</Modal>
    </Page>
  );
}
