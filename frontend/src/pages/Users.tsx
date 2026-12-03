import { Plus, Trash2 } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { Badge, Button, Chips, Code, Field, Input, Loading, Modal, Page, Section, Status, Table, Tabs } from "@/components/ui";
import { useAction, useGet } from "@/hooks";
import { ago, num, when } from "@/lib/utils";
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
  const { value: invites } = useGet<any[]>("/invitations", { refetchInterval: tab === "invites" ? 5000 : false });
  const [i, setI] = useState<any>(null);
  const [link, setLink] = useState<{ title: string; url: string } | null>(null);
  const R = ["/users", "/roles", "/teams", "/invitations"];
  const shown = (title: string) => (d: any) => { if (d.link) setLink({ title, url: d.link }); else toast.success("Email queued"); };
  const invite = useAction((b: any) => api.post<any>("/invitations", b), { refresh: R, onSuccess: (d) => { setI(null); setTab("invites"); shown("Invitation link")(d); } });
  const revoke = useAction((id: string) => api.del(`/invitations/${id}`), { refresh: R, done: "Invitation withdrawn" });
  const resetPw = useAction((id: string) => api.post<any>(`/users/${id}/reset-password`), { onSuccess: (d) => { setU(null); shown("Password reset link")(d); } });
  const resetMfa = useAction((id: string) => api.post(`/users/${id}/reset-mfa`), { refresh: R, done: "Two-step sign-in removed and sessions ended", onSuccess: () => setU(null) });
  const saveU = useAction(() => api.patch(`/users/${u.id}`, { name: u.name, role_ids: u.role_ids, is_active: u.is_active }), { refresh: R, done: "Saved", onSuccess: () => setU(null) });
  const saveR = useAction(() => api.post("/roles", r), { refresh: R, done: "Role created", onSuccess: () => setR(null) });
  const delR = useAction((id: string) => api.del(`/roles/${id}`), { refresh: R });
  const saveT = useAction(() => api.post("/teams", t), { refresh: R, done: "Team created", onSuccess: () => setT(null) });
  const delT = useAction((id: string) => api.del(`/teams/${id}`), { refresh: R });
  if (error) return <Page title="Users and roles"><p className="text-ink-2">{error.message}</p></Page>;
  if (!users || !roles) return <Loading />;
  const viewer = roles.find((x) => x.name === "Viewer")?.id;
  const add = { users: () => setI({ email: "", name: "", role_ids: [viewer] }), invites: () => setI({ email: "", name: "", role_ids: [viewer] }), roles: () => setR({ name: "", description: "", permissions: [] }), teams: () => setT({ name: "", description: "", member_ids: [] }) }[tab as "users"]!;
  return (
    <Page title="Users and roles" lede="Roles grant permissions. Nobody can grant a permission they do not hold." actions={<Button variant="primary" onClick={add}><Plus className="size-4" />{{ users: "Invite", invites: "Invite", roles: "New role", teams: "New team" }[tab as "users"]}</Button>}>
      <Tabs value={tab} onChange={setTab} items={[{ value: "users", label: `Users (${users.length})` }, { value: "invites", label: `Invitations${invites?.length ? ` (${invites.length})` : ""}` }, { value: "roles", label: "Roles" }, { value: "teams", label: "Teams" }]} />
      {tab === "users" && <Section flush><Table rows={users} keyOf={(x) => x.id} onRow={(x) => setU({ ...x, role_ids: x.roles.map((y: any) => y.id) })} cols={[{ head: "Name", cell: (x) => <div><span className="font-medium">{x.name}</span><div className="text-xs text-ink-3">{x.email}</div></div> }, { head: "Roles", cell: (x) => x.roles.map((y: any) => y.name).join(", ") }, { head: "Sign-in", cell: (x) => (x.sso ? "Single sign-on" : <span className="flex items-center gap-2">Password{x.mfa && <Badge tone="good">Two-step</Badge>}</span>) }, { head: "", cell: (x) => (!x.is_active ? <Badge tone="bad">Deactivated</Badge> : null) }, { head: "Last signed in", right: true, cell: (x) => ago(x.last_login_at) }]} /></Section>}
      {tab === "invites" && <Section flush><Table rows={invites} keyOf={(x) => x.id} empty="Nobody is waiting to join." cols={[{ head: "Email", cell: (x) => <div><span className="font-medium">{x.email}</span><div className="text-xs text-ink-3">{x.name}</div></div> }, { head: "Roles", cell: (x) => x.roles.join(", ") }, { head: "Email delivery", cell: (x) => (x.delivery ? <div><Status value={x.delivery.status === "sent" ? "delivered" : x.delivery.status} label={x.delivery.status === "sent" ? "Sent" : undefined} />{x.delivery.error && <div className="text-xs text-bad">{x.delivery.error}</div>}</div> : <span className="text-ink-3">Link given to the inviter</span>) }, { head: "Expires", right: true, cell: (x) => (x.expired ? <Badge tone="bad">Expired</Badge> : when(x.expires_at)) }, { head: "", right: true, cell: (x) => <span className="flex justify-end gap-1"><Button size="sm" onClick={() => invite.mutate({ email: x.email, name: x.name, role_ids: roles.filter((r) => x.roles.includes(r.name)).map((r) => r.id) })}>New link</Button><Button size="sm" variant="danger" onClick={() => revoke.mutate(x.id)}>Withdraw</Button></span> }]} /></Section>}
      {tab === "roles" && <div className="grid gap-4 md:grid-cols-2">{roles.map((x) => <Section key={x.id} title={x.name} note={x.description} actions={<><Badge>{num(x.users)} users</Badge>{!x.is_system && <Button variant="danger" size="icon" aria-label={`Delete ${x.name}`} onClick={() => delR.mutate(x.id)}><Trash2 className="size-3.5" /></Button>}</>}><p className="font-mono text-[11.5px] leading-5 text-ink-2">{x.permissions.join("  ")}</p></Section>)}</div>}
      {tab === "teams" && <Section flush><Table rows={teams} keyOf={(x) => x.id} empty="No teams yet." cols={[{ head: "Team", cell: (x) => <span className="font-medium">{x.name}</span> }, { head: "Members", cell: (x) => x.members.map((m: any) => m.name).join(", ") || "–" }, { head: "", right: true, cell: (x) => <Button variant="danger" size="icon" aria-label={`Delete ${x.name}`} onClick={() => delT.mutate(x.id)}><Trash2 className="size-3.5" /></Button> }]} /></Section>}
      <Modal open={!!u} onClose={() => setU(null)} title={u?.name ?? ""} footer={<>{u?.id && <Button variant="danger" onClick={() => setU({ ...u, is_active: !u.is_active })}>{u.is_active ? "Deactivate on save" : "Reactivate on save"}</Button>}<Button variant="primary" busy={saveU.isPending} onClick={() => saveU.mutate()}>Save</Button></>}>{u && <><Field label="Name"><Input value={u.name} onChange={(e) => setU({ ...u, name: e.target.value })} /></Field><div><span className="mb-1 block text-xs font-medium text-ink-2">Roles</span><Chips options={roles.map((x) => ({ value: x.id, label: x.name, hint: x.description }))} value={u.role_ids} onChange={(v) => setU({ ...u, role_ids: v })} /></div>{u.id && !u.sso && <div className="flex flex-wrap gap-2 border-t border-line pt-4"><Button size="sm" busy={resetPw.isPending} onClick={() => resetPw.mutate(u.id)}>Reset password</Button>{u.mfa && <Button size="sm" busy={resetMfa.isPending} onClick={() => resetMfa.mutate(u.id)}>Remove two-step sign-in</Button>}</div>}</>}</Modal>
      <Modal open={!!i} onClose={() => setI(null)} title="Invite someone" footer={<Button variant="primary" busy={invite.isPending} disabled={!i?.email || !i?.role_ids.length} onClick={() => invite.mutate(i)}>Invite</Button>}>{i && <><Field label="Email"><Input type="email" value={i.email} onChange={(e) => setI({ ...i, email: e.target.value })} /></Field><Field label="Name" hint="They can change it when they join"><Input value={i.name} onChange={(e) => setI({ ...i, name: e.target.value })} /></Field><div><span className="mb-1 block text-xs font-medium text-ink-2">Roles</span><Chips options={roles.map((x) => ({ value: x.id, label: x.name, hint: x.description }))} value={i.role_ids} onChange={(v) => setI({ ...i, role_ids: v })} /></div></>}</Modal>
      <Modal open={!!link} onClose={() => setLink(null)} title={link?.title ?? ""} footer={<Button variant="primary" onClick={() => { navigator.clipboard.writeText(link!.url); setLink(null); }}>Copy and close</Button>}><p className="text-ink-2">Email is not configured, so nothing was sent. Pass this link on yourself. It works once and is not shown again.</p><Code className="break-all">{link?.url}</Code></Modal>
      <Modal wide open={!!r} onClose={() => setR(null)} title="New role" footer={<Button variant="primary" busy={saveR.isPending} onClick={() => saveR.mutate()}>Create</Button>}>{r && <><Field label="Name"><Input value={r.name} onChange={(e) => setR({ ...r, name: e.target.value })} /></Field><Field label="Description"><Input value={r.description} onChange={(e) => setR({ ...r, description: e.target.value })} /></Field><Chips options={(perms ?? []).map((x) => ({ value: x.code, hint: x.description }))} value={r.permissions} onChange={(v) => setR({ ...r, permissions: v })} /></>}</Modal>
      <Modal open={!!t} onClose={() => setT(null)} title="New team" footer={<Button variant="primary" busy={saveT.isPending} onClick={() => saveT.mutate()}>Create</Button>}>{t && <><Field label="Name"><Input value={t.name} onChange={(e) => setT({ ...t, name: e.target.value })} /></Field><Chips options={users.map((x) => ({ value: x.id, label: x.name }))} value={t.member_ids} onChange={(v) => setT({ ...t, member_ids: v })} /></>}</Modal>
    </Page>
  );
}
