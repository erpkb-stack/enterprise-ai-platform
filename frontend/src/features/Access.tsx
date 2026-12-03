import { X } from "lucide-react";
import { useEffect, useState } from "react";
import { Badge, Button, Empty, Loading, Modal, Select, Toggle } from "@/components/ui";
import { useAction, useGet } from "@/hooks";
import { title } from "@/lib/utils";
import { api } from "@/services/api";

type Grant = { subject_type: string; subject_id: string; name: string };
/** Who can read a document or a whole knowledge base. `path` is the resource, e.g. /documents/{id}. */
export function AccessModal({ path, name, onClose }: { path: string | null; name: string; onClose: () => void }) {
  const { value } = useGet<{ restricted: boolean; owner: string | null; grants: Grant[] }>(path ? `${path}/access` : null, { staleTime: 0 });
  const { value: subjects } = useGet<Record<string, { id: string; name: string }[]>>(path ? "/access/subjects" : null);
  const [d, setD] = useState<{ restricted: boolean; grants: Grant[] } | null>(null);
  useEffect(() => { setD(value ? { restricted: value.restricted, grants: value.grants } : null); }, [value]);
  const save = useAction(() => api.put(`${path}/access`, { restricted: d!.restricted, grants: d!.grants.map(({ subject_type, subject_id }) => ({ subject_type, subject_id })) }), { refresh: ["/knowledge-bases", "/documents"], done: "Access saved", onSuccess: onClose });
  const add = (key: string) => { const [type, id] = key.split(":"); const s = subjects?.[type].find((x) => x.id === id); if (s && d && !d.grants.some((g) => g.subject_id === id)) setD({ ...d, grants: [...d.grants, { subject_type: type, subject_id: id, name: s.name }] }); };
  return (
    <Modal open={!!path} onClose={onClose} title={`Who can read ${name}`} footer={<Button variant="primary" disabled={!d} busy={save.isPending} onClick={() => save.mutate()}>Save</Button>}>
      {!d || !subjects ? <Loading /> : <>
        <Toggle label="Limit to chosen people" hint={d.restricted ? "Answers, traces and runs that use it are shown only to the person who asked." : path?.startsWith("/documents") ? "Anyone who can open this knowledge base can read it." : "Everyone in the organization who may search knowledge can read it."} checked={d.restricted} onChange={(v) => setD({ ...d, restricted: v })} />
        {d.restricted && <>
          <Select aria-label="Add a person, team or role" className="w-full" value="" onChange={(e) => add(e.target.value)}><option value="">Add a person, team or role</option>{["user", "team", "role"].map((t) => <optgroup key={t} label={{ user: "People", team: "Teams", role: "Roles" }[t]}>{subjects[t].filter((s) => !d.grants.some((g) => g.subject_id === s.id)).map((s) => <option key={s.id} value={`${t}:${s.id}`}>{s.name}</option>)}</optgroup>)}</Select>
          {value?.owner && <p className="text-xs text-ink-3">{value.owner} added it and can always read it.</p>}
          {d.grants.length ? <ul className="divide-y divide-line">{d.grants.map((g) => <li key={g.subject_id} className="flex items-center justify-between gap-3 py-1.5"><span>{g.name}</span><span className="flex items-center gap-2"><Badge>{g.subject_type === "user" ? "Person" : title(g.subject_type)}</Badge><Button variant="ghost" size="icon" aria-label={`Remove ${g.name}`} onClick={() => setD({ ...d, grants: d.grants.filter((x) => x !== g) })}><X className="size-3.5" /></Button></span></li>)}</ul> : <Empty>Nobody else can read it yet.</Empty>}
        </>}
      </>}
    </Modal>
  );
}
