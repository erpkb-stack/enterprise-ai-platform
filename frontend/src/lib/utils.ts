import { type ClassValue, clsx } from "clsx";
import { twMerge } from "tailwind-merge";

export const cn = (...v: ClassValue[]) => twMerge(clsx(v));

const DASH = "–";
export const num = (v: unknown, digits = 0) =>
  typeof v === "number" && Number.isFinite(v) ? v.toLocaleString(undefined, { maximumFractionDigits: digits }) : DASH;
export const compact = (v: unknown) =>
  typeof v === "number" && Number.isFinite(v) ? Intl.NumberFormat(undefined, { notation: "compact", maximumFractionDigits: 1 }).format(v) : DASH;
export const plural = (n: number, one: string, many = `${one}s`) => `${num(n)} ${n === 1 ? one : many}`;
export const pct = (v: unknown, digits = 0) => (typeof v === "number" ? `${(v * 100).toFixed(digits)}%` : DASH);
export const ms = (v: unknown) => {
  if (typeof v !== "number") return DASH;
  if (v < 1) return "<1 ms";
  if (v < 1000) return `${Math.round(v)} ms`;
  if (v < 60000) return `${(v / 1000).toFixed(1)} s`;
  return `${Math.floor(v / 60000)}m ${Math.round((v % 60000) / 1000)}s`;
};
export const usd = (v: unknown) => (typeof v === "number" ? (v === 0 ? "$0.00" : v < 0.01 ? `$${v.toFixed(5)}` : `$${v.toFixed(2)}`) : "Unpriced");
export const bytes = (v: number) => (v < 1024 ? `${v} B` : v < 1048576 ? `${(v / 1024).toFixed(1)} KB` : `${(v / 1048576).toFixed(1)} MB`);
export const ago = (v?: string | null) => {
  if (!v) return DASH;
  const s = (Date.now() - new Date(v).getTime()) / 1000;
  if (s < 45) return "just now";
  if (s < 3600) return `${Math.max(1, Math.round(s / 60))}m ago`;
  if (s < 86400) return `${Math.round(s / 3600)}h ago`;
  if (s < 86400 * 14) return `${Math.round(s / 86400)}d ago`;
  return new Date(v).toLocaleDateString();
};
export const when = (v?: string | null) => (v ? new Date(v).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" }) : DASH);
export const title = (s: string) => {
  const t = s.replace(/[_-]+/g, " ");
  return t.charAt(0).toUpperCase() + t.slice(1);
};
export const period = (v: unknown, column = "") => {
  const s = String(v);
  const m = /^(\d{4})-(\d{2})-01$/.exec(s);
  if (!m) return s;
  if (/quarter/i.test(column)) return `Q${Math.floor((+m[2] - 1) / 3) + 1} ${m[1]}`;
  if (/year/i.test(column)) return m[1];
  return new Date(+m[1], +m[2] - 1).toLocaleString(undefined, { month: "short", year: "numeric" });
};
