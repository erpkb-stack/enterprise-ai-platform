import { Activity, BarChart3, BookOpen, Bot, Brain, CheckCheck, FlaskConical, GitBranch, LayoutDashboard, LogOut, Menu, MessageSquareText, Monitor, Moon, Network, Plug, Settings, SlidersHorizontal, Sun, Users, Wallet, Waypoints, Wrench, X } from "lucide-react";
import { useEffect, useState } from "react";
import { NavLink, Outlet, useLocation, useNavigate } from "react-router-dom";
import { Button } from "@/components/ui";
import { useCan, useGet, useMe } from "@/hooks";
import { cn } from "@/lib/utils";
import { api } from "@/services/api";
import { useSession, useUi } from "@/stores/session";
import type { Approval } from "@/types";

const NAV: { group: string; items: [string, string, typeof Bot, string?][] }[] = [
  { group: "", items: [["/", "Dashboard", LayoutDashboard], ["/playground", "Playground", MessageSquareText], ["/analytics", "Analytics", BarChart3, "analytics.query"]] },
  { group: "Build", items: [["/agents", "Agents", Bot], ["/workflows", "Workflows", GitBranch], ["/approvals", "Approvals", CheckCheck]] },
  { group: "Connect", items: [["/mcp", "MCP servers", Plug], ["/tools", "Tools", Wrench], ["/models", "Model gateway", Network]] },
  { group: "Know", items: [["/knowledge", "Knowledge", BookOpen], ["/pipeline", "RAG pipeline", SlidersHorizontal], ["/memory", "Memory", Brain]] },
  { group: "Assure", items: [["/evaluation", "Evaluation", FlaskConical], ["/observability", "Observability", Activity], ["/traces", "Traces", Waypoints]] },
  { group: "Administer", items: [["/users", "Users and roles", Users, "users.manage"], ["/budgets", "Budgets", Wallet, "observability.read"], ["/settings", "Settings", Settings]] },
];
export const Mark = ({ className }: { className?: string }) => (
  <svg viewBox="0 0 32 32" className={className} aria-hidden><path d="M7 23v-7.5a9 9 0 0 1 18 0V23" fill="none" stroke="currentColor" strokeWidth="2.8" strokeLinecap="round" /><circle cx="16" cy="15.5" r="3" fill="var(--accent)" /><path d="M16 19v6" stroke="currentColor" strokeWidth="2.8" strokeLinecap="round" /></svg>
);

export default function AppLayout() {
  const { value: me } = useMe();
  const can = useCan();
  const { theme, setTheme } = useUi();
  const clear = useSession((s) => s.clear);
  const nav = useNavigate();
  const { pathname } = useLocation();
  const [open, setOpen] = useState(false);
  const { value: pending } = useGet<Approval[]>("/approvals", { refetchInterval: 15000 });
  useEffect(() => { setOpen(false); window.scrollTo(0, 0); }, [pathname]);
  const signOut = async () => { await api.post("/auth/logout").catch(() => null); clear(); nav("/sign-in"); };
  const ThemeIcon = { system: Monitor, light: Sun, dark: Moon }[theme];
  const next = { system: "light", light: "dark", dark: "system" } as const;
  return (
    <div className="min-h-screen lg:pl-[232px]">
      <header className="sticky top-0 z-20 flex h-12 items-center gap-3 border-b border-line bg-canvas/90 px-4 backdrop-blur lg:hidden">
        <Button variant="ghost" size="icon" aria-label="Open navigation" onClick={() => setOpen(true)}><Menu className="size-4.5" /></Button>
        <Mark className="size-5" /><span className="font-semibold">EIAOP</span>
      </header>
      {open && <button aria-label="Close navigation" className="fixed inset-0 z-30 bg-black/30 lg:hidden" onClick={() => setOpen(false)} />}
      <aside className={cn("fixed inset-y-0 left-0 z-40 flex w-[232px] flex-col border-r border-line bg-canvas transition-transform lg:translate-x-0", open ? "translate-x-0 shadow-(--shadow-pop)" : "-translate-x-full")}>
        <div className="flex items-center gap-2.5 px-5 pb-3 pt-5">
          <Mark className="size-6" />
          <div className="min-w-0 leading-tight"><div className="text-[15px] font-semibold tracking-tight">EIAOP</div><div className="truncate text-[11px] text-ink-3">{me?.organization.name ?? " "}</div></div>
          <Button variant="ghost" size="icon" className="ml-auto lg:hidden" aria-label="Close" onClick={() => setOpen(false)}><X className="size-4" /></Button>
        </div>
        <nav aria-label="Main" className="min-h-0 flex-1 overflow-y-auto px-3 pb-4">
          {NAV.map((g) => {
            const items = g.items.filter(([, , , perm]) => !perm || can(perm));
            return items.length ? (
              <div key={g.group} className="mt-3 first:mt-0">
                {g.group && <div className="px-2.5 pb-1 text-[11px] font-medium text-ink-3">{g.group}</div>}
                {items.map(([to, label, Icon]) => (
                  <NavLink key={to} to={to} end={to === "/"} className={({ isActive }) => cn("flex h-7.5 items-center gap-2.5 rounded-lg px-2.5 text-[13px] transition-colors", isActive ? "bg-ink/8 font-medium text-ink" : "text-ink-2 hover:bg-hover hover:text-ink")}>
                    {({ isActive }) => (<><Icon className={cn("size-4", isActive && "text-accent")} strokeWidth={1.75} /><span className="flex-1">{label}</span>{to === "/approvals" && !!pending?.length && <span className="tnum rounded-full bg-warn-soft px-1.5 text-[11px] font-medium text-warn">{pending.length}</span>}</>)}
                  </NavLink>
                ))}
              </div>
            ) : null;
          })}
        </nav>
        <div className="flex items-center gap-1 border-t border-line p-3">
          <div className="min-w-0 flex-1 px-2 leading-tight"><div className="truncate text-[13px] font-medium">{me?.name}</div><div className="truncate text-[11px] text-ink-3">{me?.roles.join(", ")}</div></div>
          <Button variant="ghost" size="icon" title={`Theme: ${theme}`} aria-label={`Theme: ${theme}`} onClick={() => setTheme(next[theme])}><ThemeIcon className="size-4" /></Button>
          <Button variant="ghost" size="icon" title="Sign out" aria-label="Sign out" onClick={signOut}><LogOut className="size-4" /></Button>
        </div>
      </aside>
      <main><Outlet /></main>
    </div>
  );
}
