import { useEffect, useState, type FormEvent } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { Button, ErrorNote, Field, Input } from "@/components/ui";
import { AuthShell } from "@/features/AuthShell";
import { CodeInput, RecoveryCodes, ScanSecret } from "@/features/Mfa";
import { useGet } from "@/hooks";
import { api } from "@/services/api";
import { useSession } from "@/stores/session";

type Step = { kind: "form" } | { kind: "code"; challenge: string; recovery?: boolean } | { kind: "scan"; challenge: string; secret: string; uri: string } | { kind: "saved"; session: any; codes: string[] } | { kind: "sent"; message: string };
const submitClass = "h-10 w-full";
const LinkButton = ({ onClick, children }: { onClick: () => void; children: string }) => <button type="button" className="block text-[13px] text-accent hover:underline" onClick={onClick}>{children}</button>;

/** Runs one step at a time, keeping its error and busy state. */
function useSteps() {
  const [step, setStep] = useState<Step>({ kind: "form" });
  const [err, setErr] = useState<Error | null>(null);
  const [busy, setBusy] = useState(false);
  const [code, setCode] = useState("");
  const set = useSession((s) => s.set);
  const nav = useNavigate();
  const from = (useLocation().state as any)?.from ?? "/";
  const enter = (session: any) => { set(session); nav(from, { replace: true }); };
  const run = (fn: () => Promise<void>) => async (e?: FormEvent) => {
    e?.preventDefault();
    setBusy(true); setErr(null);
    try { await fn(); } catch (x) { setErr(x as Error); } finally { setBusy(false); }
  };
  const go = (s: Step) => { setCode(""); setErr(null); setStep(s); };
  /** A sign-in answer is a session, a request for a code, or a request to set one up. */
  const proceed = async (d: any) => {
    if (d.mfa_required) go({ kind: "code", challenge: d.challenge });
    else if (d.mfa_enrollment_required) go({ kind: "scan", challenge: d.challenge, ...(await api.post<any>("/auth/mfa/enroll/begin", { challenge: d.challenge })).data });
    else enter(d);
  };
  return { step, go, err, setErr, busy, run, code, setCode, enter, proceed };
}
function StepView({ s }: { s: ReturnType<typeof useSteps> }) {
  const { step } = s;
  if (step.kind === "code")
    return (
      <AuthShell title="Two-step sign-in" lede={step.recovery ? "Enter one of the codes you saved." : "Enter the code from your authenticator app."}>
        <form className="mt-7 space-y-4" onSubmit={s.run(async () => s.enter((await api.post("/auth/mfa/verify", { challenge: step.challenge, code: s.code })).data))}>
          <CodeInput key={String(step.recovery)} value={s.code} onChange={s.setCode} recovery={step.recovery} />
          {s.err && <ErrorNote error={s.err} />}
          <Button type="submit" variant="primary" busy={s.busy} className={submitClass}>Continue</Button>
        </form>
        <div className="mt-6 space-y-2"><LinkButton onClick={() => s.go({ ...step, recovery: !step.recovery })}>{step.recovery ? "Use my authenticator app" : "Use a recovery code"}</LinkButton><LinkButton onClick={() => s.go({ kind: "form" })}>Start again</LinkButton></div>
      </AuthShell>
    );
  if (step.kind === "scan")
    return (
      <AuthShell title="Set up two-step sign-in" lede="Your organization requires it. Scan this with any authenticator app, then enter the code it shows.">
        <form className="mt-6 space-y-4" onSubmit={s.run(async () => { const d = (await api.post<any>("/auth/mfa/enroll/confirm", { challenge: step.challenge, code: s.code })).data; s.go({ kind: "saved", session: d, codes: d.recovery_codes }); })}>
          <ScanSecret secret={step.secret} uri={step.uri} />
          <CodeInput value={s.code} onChange={s.setCode} />
          {s.err && <ErrorNote error={s.err} />}
          <Button type="submit" variant="primary" busy={s.busy} className={submitClass}>Turn on</Button>
        </form>
      </AuthShell>
    );
  if (step.kind === "saved")
    return <AuthShell title="Save your recovery codes"><div className="mt-6 space-y-5"><RecoveryCodes codes={step.codes} /><Button variant="primary" className={submitClass} onClick={() => s.enter(step.session)}>I have saved them</Button></div></AuthShell>;
  return <AuthShell title="Check your email" lede={step.kind === "sent" ? step.message : ""}><div className="mt-6"><LinkButton onClick={() => s.go({ kind: "form" })}>Back to sign in</LinkButton></div></AuthShell>;
}

export default function SignIn() {
  const [mode, setMode] = useState<"in" | "up" | "forgot">("in");
  const [f, setF] = useState({ email: "", password: "", name: "", organization: "" });
  const { value: cfg } = useGet<{ oidc: boolean; registration: boolean; email: boolean; demo: { email: string; password: string } | null }>("/auth/config");
  const s = useSteps();
  const { enter, setErr } = s;
  useEffect(() => {
    const m = /refresh=([^&]+)/.exec(location.hash); // returning from single sign-on
    if (!m) return;
    history.replaceState(null, "", "/sign-in");
    api.post<any>("/auth/refresh", { refresh_token: m[1] }).then((r) => enter(r.data), setErr);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  if (s.step.kind !== "form") return <StepView s={s} />;
  const swap = (m: typeof mode) => { setMode(m); setErr(null); };
  const submit = s.run(async () => {
    if (mode === "forgot") return s.go({ kind: "sent", message: (await api.post<any>("/auth/password/forgot", { email: f.email })).data.message });
    await s.proceed((await api.post<any>(mode === "in" ? "/auth/login" : "/auth/register", mode === "in" ? { email: f.email, password: f.password } : f)).data);
  });
  const bind = (k: keyof typeof f) => ({ value: f[k], onChange: (e: any) => setF({ ...f, [k]: e.target.value }), required: true });
  return (
    <AuthShell title={{ in: "Sign in", up: "Create a workspace", forgot: "Reset your password" }[mode]} lede={{ in: "Agents, knowledge and data for your organization.", up: "You become the first administrator.", forgot: "We will email you a link to choose a new one." }[mode]}>
      <form onSubmit={submit} className="mt-7 space-y-4">
        {mode === "up" && <><Field label="Organization"><Input {...bind("organization")} /></Field><Field label="Your name"><Input autoComplete="name" {...bind("name")} /></Field></>}
        <Field label="Work email"><Input type="email" autoComplete="email" {...bind("email")} /></Field>
        {mode !== "forgot" && <Field label="Password" hint={mode === "up" ? "At least 12 characters with three kinds of character." : undefined}><Input type="password" autoComplete={mode === "in" ? "current-password" : "new-password"} {...bind("password")} /></Field>}
        {s.err && <ErrorNote error={s.err} />}
        <Button type="submit" variant="primary" busy={s.busy} className={submitClass}>{{ in: "Sign in", up: "Create workspace", forgot: "Email me a link" }[mode]}</Button>
      </form>
      {cfg?.demo && mode === "in" && (
        <div className="mt-3">
          <Button type="button" className="h-10 w-full" onClick={() => { setF({ ...f, email: cfg.demo!.email, password: cfg.demo!.password }); setErr(null); }}>
            Use the demo account
          </Button>
          <p className="mt-1.5 text-center text-[12px] text-ink-3">Fills in a shared, read-only account. Then choose Sign in.</p>
        </div>
      )}
      {cfg?.oidc && mode === "in" && <Button asChild className="mt-3 h-10 w-full"><a href="/api/v1/auth/oidc/login">Continue with single sign-on</a></Button>}
      <div className="mt-6 space-y-2">
        {mode === "in" && cfg && (cfg.email ? <LinkButton onClick={() => swap("forgot")}>I forgot my password</LinkButton> : <p className="text-[13px] text-ink-3">Forgot your password? Ask your administrator for a reset link.</p>)}
        {cfg?.registration && mode === "in" && <LinkButton onClick={() => swap("up")}>Create a workspace</LinkButton>}
        {mode !== "in" && <LinkButton onClick={() => swap("in")}>Back to sign in</LinkButton>}
      </div>
    </AuthShell>
  );
}

/** The token arrives in the fragment, which browsers never send to a server, and is cleared from the address bar at once. */
function useLinkToken() {
  const [token] = useState(() => new URLSearchParams(location.hash.slice(1)).get("token") ?? "");
  useEffect(() => { history.replaceState(null, "", location.pathname); }, []);
  return token;
}
export function AcceptInvite() {
  const token = useLinkToken();
  const s = useSteps();
  const [info, setInfo] = useState<{ email: string; organization: string } | null>(null);
  const [bad, setBad] = useState<Error | null>(null);
  const [f, setF] = useState({ name: "", password: "" });
  useEffect(() => { api.post<any>("/auth/invitations/inspect", { token }).then((r) => { setInfo(r.data); setF((x) => ({ ...x, name: r.data.name })); }, setBad); }, [token]);
  const nav = useNavigate();
  if (s.step.kind !== "form") return <StepView s={s} />;
  if (bad) return <AuthShell title="This invitation cannot be used"><div className="mt-6 space-y-4"><ErrorNote error={bad} /><LinkButton onClick={() => nav("/sign-in")}>Go to sign in</LinkButton></div></AuthShell>;
  if (!info) return <AuthShell title="Opening your invitation">{null}</AuthShell>;
  return (
    <AuthShell title={`Join ${info.organization}`} lede={info.email}>
      <form className="mt-7 space-y-4" onSubmit={s.run(async () => s.proceed((await api.post<any>("/auth/invitations/accept", { token, ...f })).data))}>
        <Field label="Your name"><Input required autoComplete="name" value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} /></Field>
        <Field label="Choose a password" hint="At least 12 characters with three kinds of character."><Input required type="password" autoComplete="new-password" value={f.password} onChange={(e) => setF({ ...f, password: e.target.value })} /></Field>
        {s.err && <ErrorNote error={s.err} />}
        <Button type="submit" variant="primary" busy={s.busy} className={submitClass}>Join</Button>
      </form>
    </AuthShell>
  );
}
export function ResetPassword() {
  const token = useLinkToken();
  const s = useSteps();
  const [password, setPassword] = useState("");
  const [done, setDone] = useState(false);
  const nav = useNavigate();
  if (done) return <AuthShell title="Password changed" lede="Every earlier session has been signed out."><Button variant="primary" className="mt-6 h-10 w-full" onClick={() => nav("/sign-in")}>Sign in</Button></AuthShell>;
  return (
    <AuthShell title="Choose a new password">
      <form className="mt-7 space-y-4" onSubmit={s.run(async () => { await api.post("/auth/password/reset", { token, password }); setDone(true); })}>
        <Field label="New password" hint="At least 12 characters with three kinds of character."><Input required type="password" autoComplete="new-password" value={password} onChange={(e) => setPassword(e.target.value)} /></Field>
        {s.err && <ErrorNote error={s.err} />}
        <Button type="submit" variant="primary" busy={s.busy} className={submitClass}>Change password</Button>
      </form>
    </AuthShell>
  );
}
