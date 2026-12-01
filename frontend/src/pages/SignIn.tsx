import { useEffect, useState, type FormEvent } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { Button, ErrorNote, Field, Input } from "@/components/ui";
import { useGet } from "@/hooks";
import { Mark } from "@/layouts/AppLayout";
import { api } from "@/services/api";
import { useSession } from "@/stores/session";

const LAYERS = ["Experience", "API and identity", "Agent platform", "Intelligence", "Data infrastructure", "Operations"];
export default function SignIn() {
  const [mode, setMode] = useState<"in" | "up">("in");
  const [f, setF] = useState({ email: "", password: "", name: "", organization: "" });
  const [err, setErr] = useState<Error | null>(null);
  const [busy, setBusy] = useState(false);
  const { value: cfg } = useGet<{ oidc: boolean; registration: boolean }>("/auth/config");
  const set = useSession((s) => s.set);
  const nav = useNavigate();
  const from = (useLocation().state as any)?.from ?? "/";
  useEffect(() => {
    const m = /refresh=([^&]+)/.exec(location.hash); // returning from single sign-on
    if (!m) return;
    history.replaceState(null, "", "/sign-in");
    api.post<any>("/auth/refresh", { refresh_token: m[1] }).then((r) => { set(r.data); nav("/"); }, setErr);
  }, [nav, set]);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true); setErr(null);
    try {
      const r = await api.post<any>(mode === "in" ? "/auth/login" : "/auth/register", mode === "in" ? { email: f.email, password: f.password } : f);
      set(r.data); nav(from, { replace: true });
    } catch (x) { setErr(x as Error); } finally { setBusy(false); }
  };
  const bind = (k: keyof typeof f) => ({ value: f[k], onChange: (e: any) => setF({ ...f, [k]: e.target.value }), required: true });
  return (
    <div className="grid min-h-screen lg:grid-cols-[1fr_1.1fr]">
      <main className="flex items-center justify-center bg-panel px-6 py-12">
        <div className="w-full max-w-[340px]">
          <Mark className="size-9" />
          <h1 className="mt-6 text-[28px] font-semibold leading-tight">{mode === "in" ? "Sign in" : "Create a workspace"}</h1>
          <p className="mt-1 text-ink-2">{mode === "in" ? "Agents, knowledge and data for your organization." : "You become the first administrator."}</p>
          <form onSubmit={submit} className="mt-7 space-y-4">
            {mode === "up" && <><Field label="Organization"><Input {...bind("organization")} /></Field><Field label="Your name"><Input autoComplete="name" {...bind("name")} /></Field></>}
            <Field label="Work email"><Input type="email" autoComplete="email" {...bind("email")} /></Field>
            <Field label="Password" hint={mode === "up" ? "At least 12 characters with three kinds of character." : undefined}><Input type="password" autoComplete={mode === "in" ? "current-password" : "new-password"} {...bind("password")} /></Field>
            {err && <ErrorNote error={err} />}
            <Button type="submit" variant="primary" busy={busy} className="h-10 w-full">{mode === "in" ? "Sign in" : "Create workspace"}</Button>
          </form>
          {cfg?.oidc && <Button asChild className="mt-3 h-10 w-full"><a href="/api/v1/auth/oidc/login">Continue with single sign-on</a></Button>}
          {cfg?.registration && <button type="button" className="mt-6 text-[13px] text-accent hover:underline" onClick={() => { setMode(mode === "in" ? "up" : "in"); setErr(null); }}>{mode === "in" ? "Create a workspace" : "I already have an account"}</button>}
        </div>
      </main>
      <aside aria-hidden className="hidden flex-col justify-end overflow-hidden bg-[#1b1c1f] p-14 text-white lg:flex">
        <svg viewBox="0 0 520 400" className="my-auto w-full max-w-[600px] self-center" fill="none">
          {LAYERS.map((l, i) => (
            <g key={l} transform={`translate(${i * 9} ${i * 60})`}>
              <path d="M20 40 H410 L460 10 H70 Z" fill={i === 2 ? "#5c9ff8" : "#fff"} fillOpacity={i === 2 ? 0.95 : 0.05 + i * 0.012} stroke="#fff" strokeOpacity={i === 2 ? 0 : 0.28} />
              <text x="84" y="31" fontSize="13" fill={i === 2 ? "#0c1420" : "#fff"} fillOpacity={i === 2 ? 1 : 0.82} fontWeight={i === 2 ? 600 : 400}>{l}</text>
              {i < 5 && <path d="M240 42 L249 68" stroke="#fff" strokeOpacity=".3" strokeDasharray="2 4" />}
            </g>
          ))}
        </svg>
        <p className="max-w-md text-[22px] font-semibold leading-snug tracking-tight">Every answer carries its sources, its trace and its cost.</p>
        <p className="mt-2 max-w-md text-white/60">Enterprise Intelligence and Agent Orchestration Platform</p>
      </aside>
    </div>
  );
}
