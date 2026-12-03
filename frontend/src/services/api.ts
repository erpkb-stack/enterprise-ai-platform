import { useSession } from "@/stores/session";
import type { Meta } from "@/types";

export class ApiError extends Error {
  constructor(public code: string, message: string, public details: any, public status: number, public requestId?: string) {
    super(message);
  }
}
export interface Envelope<T> { data: T; meta: Meta }
const BASE = "/api/v1";
let refreshing: Promise<boolean> | null = null;

async function renew(): Promise<boolean> {
  const { refresh, set, clear } = useSession.getState();
  if (!refresh) return false;
  // One refresh at a time: two concurrent ones would replay a rotated token and end the session.
  refreshing ??= fetch(`${BASE}/auth/refresh`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ refresh_token: refresh }) })
    .then(async (r) => {
      if (r.ok) { set((await r.json()).data); return true; }
      if (r.status === 401) clear();
      return false;
    })
    .catch(() => false)
    .finally(() => { refreshing = null; });
  return refreshing;
}
export const ensureSession = () => (useSession.getState().access ? Promise.resolve(true) : renew());

async function raw(method: string, path: string, body?: unknown, headers: Record<string, string> = {}, retry = true): Promise<Response> {
  const token = useSession.getState().access;
  const form = body instanceof FormData;
  const res = await fetch(BASE + path, {
    method,
    headers: { ...(token ? { Authorization: `Bearer ${token}` } : {}), ...(body && !form ? { "Content-Type": "application/json" } : {}), ...headers },
    body: form ? body : body === undefined ? undefined : JSON.stringify(body),
  });
  if (res.status === 401 && retry && !/^\/auth\/(login|mfa\/(verify|enroll)|password|invitations)/.test(path) && (await renew())) return raw(method, path, body, headers, false);
  if (!res.ok) {
    const j = await res.json().catch(() => null);
    throw new ApiError(j?.error?.code ?? "network", j?.error?.message ?? "The server did not respond", j?.error?.details ?? {}, res.status, j?.meta?.request_id);
  }
  return res;
}
const json = async <T>(p: Promise<Response>) => (await (await p).json()) as Envelope<T>;
export const api = {
  get: <T>(path: string) => json<T>(raw("GET", path)),
  post: <T>(path: string, body?: unknown, headers?: Record<string, string>) => json<T>(raw("POST", path, body ?? {}, headers)),
  put: <T>(path: string, body?: unknown) => json<T>(raw("PUT", path, body)),
  patch: <T>(path: string, body?: unknown) => json<T>(raw("PATCH", path, body)),
  del: <T>(path: string) => json<T>(raw("DELETE", path)),
  upload: <T>(path: string, file: File, fields: Record<string, string> = {}) => { const f = new FormData(); f.append("file", file); Object.entries(fields).forEach(([k, v]) => f.append(k, v)); return json<T>(raw("POST", path, f)); },
};

export interface StreamEvent { type: string; [k: string]: any }
/** Server-sent events over fetch, because EventSource cannot send an Authorization header. */
export async function stream(method: "GET" | "POST", path: string, body: unknown, onEvent: (e: StreamEvent) => void, signal?: AbortSignal) {
  const token = useSession.getState().access;
  const open = () => fetch(BASE + path, { method, signal, headers: { Authorization: `Bearer ${useSession.getState().access ?? token}`, ...(body ? { "Content-Type": "application/json" } : {}) }, body: body ? JSON.stringify(body) : undefined });
  let res = await open();
  if (res.status === 401 && (await renew())) res = await open();
  if (!res.ok || !res.body) {
    const j = await res.json().catch(() => null);
    throw new ApiError(j?.error?.code ?? "network", j?.error?.message ?? "Stream failed", j?.error?.details, res.status);
  }
  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
  let buf = "";
  for (;;) {
    const { done, value } = await reader.read();
    if (done) return;
    buf += value;
    const parts = buf.split("\n\n");
    buf = parts.pop() ?? "";
    for (const part of parts) {
      const line = part.split("\n").find((l) => l.startsWith("data: "));
      if (line) onEvent(JSON.parse(line.slice(6)));
    }
  }
}
