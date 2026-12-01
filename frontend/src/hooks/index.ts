import { useMutation, useQuery, useQueryClient, type UseQueryOptions } from "@tanstack/react-query";
import { toast } from "sonner";
import { api, ApiError, type Envelope } from "@/services/api";
import type { Me } from "@/types";

/** Read an endpoint. The path is the cache key, so `refresh("/agents")` invalidates everything beneath it. */
export function useGet<T>(path: string | null, opts: Partial<UseQueryOptions<Envelope<T>, ApiError>> = {}) {
  const q = useQuery<Envelope<T>, ApiError>({ queryKey: path ? [path.split("?")[0], path] : ["off"], queryFn: () => api.get<T>(path!), enabled: !!path, ...opts });
  return { ...q, value: q.data?.data, meta: q.data?.meta };
}
export function useRefresh() {
  const qc = useQueryClient();
  return (...prefixes: string[]) => qc.invalidateQueries({ predicate: (q) => prefixes.some((p) => String(q.queryKey[0]).startsWith(p)) });
}
export function useAction<V = void, R = unknown>(fn: (v: V) => Promise<Envelope<R>>, o: { done?: string | ((r: R) => string); refresh?: string[]; onSuccess?: (r: R, v: V) => void } = {}) {
  const refresh = useRefresh();
  return useMutation<Envelope<R>, ApiError, V>({
    mutationFn: fn,
    onSuccess: (r, v) => {
      if (o.refresh) refresh(...o.refresh);
      if (o.done) toast.success(typeof o.done === "function" ? o.done(r.data) : o.done);
      o.onSuccess?.(r.data, v);
    },
    onError: showError,
  });
}
export function showError(e: unknown) {
  const err = e as ApiError;
  const d = err.details as any;
  const extra = d?.problems ?? d?.missing ?? d?.columns ?? d?.fields?.map((f: any) => `${f.field}: ${f.message}`) ?? (d && Object.keys(d).length && err.code === "validation_error" ? Object.entries(d).map(([k, v]) => `${k}: ${v}`) : null);
  toast.error(err.message || "Something went wrong", { description: Array.isArray(extra) ? extra.join(", ") : undefined });
}
export const useMe = () => useGet<Me>("/auth/me", { staleTime: 60_000 });
export function useCan() {
  const { value } = useMe();
  return (code: string) => !!value?.permissions.includes(code);
}
