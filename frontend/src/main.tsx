import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { lazy, StrictMode, Suspense, useEffect, useState, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter, Navigate, Route, Routes, useLocation } from "react-router-dom";
import { Toaster } from "sonner";
import { Empty, Loading } from "@/components/ui";
import AppLayout from "@/layouts/AppLayout";
import SignIn, { AcceptInvite, ResetPassword } from "@/pages/SignIn";
import { ApiError, ensureSession } from "@/services/api";
import { useSession, useUi } from "@/stores/session";
import "./index.css";

const page = (f: () => Promise<{ default: () => ReactNode }>) => lazy(f as any);
const routes: [string, any][] = [
  ["/", page(() => import("@/pages/Dashboard"))], ["/agents", page(() => import("@/pages/Agents"))], ["/agents/:slug", page(() => import("@/pages/AgentStudio"))],
  ["/workflows", page(() => import("@/pages/Workflows"))], ["/workflows/:id", page(() => import("@/pages/WorkflowBuilder"))], ["/playground", page(() => import("@/pages/Playground"))],
  ["/approvals", page(() => import("@/pages/Approvals"))], ["/mcp", page(() => import("@/pages/McpServers"))], ["/tools", page(() => import("@/pages/Tools"))],
  ["/knowledge", page(() => import("@/pages/Knowledge"))], ["/pipeline", page(() => import("@/pages/Pipeline"))], ["/memory", page(() => import("@/pages/Memory"))],
  ["/analytics", page(() => import("@/pages/Analytics"))], ["/models", page(() => import("@/pages/Models"))], ["/evaluation", page(() => import("@/pages/Evaluation"))],
  ["/observability", page(() => import("@/pages/Observability"))], ["/traces", page(() => import("@/pages/Traces"))], ["/traces/:id", page(() => import("@/pages/Traces"))],
  ["/budgets", page(() => import("@/pages/Budgets"))], ["/users", page(() => import("@/pages/Users"))], ["/settings", page(() => import("@/pages/Settings"))],
];
const qc = new QueryClient({ defaultOptions: { queries: { retry: (n, e) => n < 1 && !(e instanceof ApiError && e.status < 500), staleTime: 5000, refetchOnWindowFocus: false } } });

function Guard({ children }: { children: ReactNode }) {
  const [state, set] = useState<"wait" | "in" | "out">("wait");
  const refresh = useSession((s) => s.refresh);
  const loc = useLocation();
  useEffect(() => { ensureSession().then((ok) => set(ok ? "in" : "out")); }, []);
  useEffect(() => { if (!refresh && state === "in") { qc.clear(); set("out"); } }, [refresh, state]);
  if (state === "wait") return <Loading label="Opening your workspace" />;
  return state === "in" ? children : <Navigate to="/sign-in" state={{ from: loc.pathname }} replace />;
}
function Toasts() { const t = useUi((s) => s.theme); return <Toaster theme={t} position="bottom-right" richColors closeButton />; }
createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <QueryClientProvider client={qc}>
      <BrowserRouter>
        <Suspense fallback={<Loading />}>
          <Routes>
            <Route path="/sign-in" element={<SignIn />} />
            <Route path="/accept-invite" element={<AcceptInvite />} />
            <Route path="/reset-password" element={<ResetPassword />} />
            <Route element={<Guard><AppLayout /></Guard>}>
              {routes.map(([p, C]) => <Route key={p} path={p} element={<Suspense fallback={<Loading />}><C /></Suspense>} />)}
              <Route path="*" element={<Empty>This page does not exist.</Empty>} />
            </Route>
          </Routes>
        </Suspense>
        <Toasts />
      </BrowserRouter>
    </QueryClientProvider>
  </StrictMode>,
);
