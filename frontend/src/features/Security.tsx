import { useState } from "react";
import { Badge, Button, ErrorNote, Field, Input, Loading, Modal, Section } from "@/components/ui";
import { CodeInput, RecoveryCodes, ScanSecret } from "@/features/Mfa";
import { useAction, useGet } from "@/hooks";
import { api } from "@/services/api";

/** A person's own two-step sign-in. */
export default function Security() {
  const { value: m } = useGet<{ enabled: boolean; required: boolean; password_account: boolean; recovery_codes_left: number }>("/auth/mfa");
  const [open, setOpen] = useState<"" | "on" | "off" | "codes">("");
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [scan, setScan] = useState<{ secret: string; uri: string } | null>(null);
  const [codes, setCodes] = useState<string[] | null>(null);
  const R = { refresh: ["/auth/mfa"] };
  const close = () => { setOpen(""); setPassword(""); setCode(""); setScan(null); setCodes(null); };
  const begin = useAction(() => api.post<any>("/auth/mfa/begin", { password }), { onSuccess: (d) => setScan(d) });
  const confirm = useAction(() => api.post<any>("/auth/mfa/confirm", { code }), { ...R, onSuccess: (d) => setCodes(d.recovery_codes) });
  const off = useAction(() => api.post("/auth/mfa/disable", { password, code }), { ...R, done: "Two-step sign-in is off", onSuccess: close });
  const renew = useAction(() => api.post<any>("/auth/mfa/recovery-codes", { password, code }), { ...R, onSuccess: (d) => setCodes(d.recovery_codes) });
  if (!m) return <Loading />;
  const pass = <Field label="Your password"><Input type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} /></Field>;
  const err = begin.error ?? confirm.error ?? off.error ?? renew.error;
  return (
    <Section title="Two-step sign-in" note="A code from your phone as well as your password" className="max-w-2xl" actions={m.enabled ? <Badge tone="good">On</Badge> : <Badge tone={m.required ? "warn" : "plain"}>Off</Badge>}>
      {!m.password_account ? <p className="text-ink-2">You sign in through your identity provider, which manages two-step sign-in.</p> : m.enabled ? (
        <><p className="text-ink-2">{m.recovery_codes_left} of 10 recovery codes left.{m.required && " Your organization requires two-step sign-in, so it cannot be turned off."}</p><div className="mt-3 flex gap-2"><Button onClick={() => setOpen("codes")}>New recovery codes</Button>{!m.required && <Button variant="danger" onClick={() => setOpen("off")}>Turn off</Button>}</div></>
      ) : <><p className="text-ink-2">{m.required ? "Your organization requires this. Turn it on now, or you will be asked at your next sign-in." : "Turning it on signs out your other devices."}</p><Button variant="primary" className="mt-3" onClick={() => setOpen("on")}>Turn on</Button></>}
      <Modal open={!!open} onClose={close} title={codes ? "Save your recovery codes" : { "": "", on: "Turn on two-step sign-in", off: "Turn off two-step sign-in", codes: "Replace recovery codes" }[open]}
        footer={codes ? <Button variant="primary" onClick={close}>I have saved them</Button> : open === "on" ? (scan ? <Button variant="primary" busy={confirm.isPending} disabled={code.length !== 6} onClick={() => confirm.mutate()}>Turn on</Button> : <Button variant="primary" busy={begin.isPending} disabled={!password} onClick={() => begin.mutate()}>Continue</Button>) : open === "off" ? <Button variant="danger" busy={off.isPending} disabled={!password || code.length < 6} onClick={() => off.mutate()}>Turn off</Button> : <Button variant="primary" busy={renew.isPending} disabled={!password || code.length < 6} onClick={() => renew.mutate()}>Replace</Button>}>
        {codes ? <RecoveryCodes codes={codes} /> : open === "on" && scan ? <><p className="text-ink-2">Scan this with an authenticator app, then enter the code it shows.</p><ScanSecret {...scan} /><CodeInput value={code} onChange={setCode} /></> : <>{pass}{open !== "on" && <CodeInput label="Code" value={code} onChange={setCode} recovery autoFocus={false} />}{open !== "on" && <p className="text-xs text-ink-3">A code from your app or an unused recovery code.</p>}</>}
        {err && !codes && <ErrorNote error={err} />}
      </Modal>
    </Section>
  );
}
