import * as D from "@radix-ui/react-dialog";
import * as S from "@radix-ui/react-switch";
import * as T from "@radix-ui/react-tabs";
import { AlertCircle, Check, CircleDashed, CircleSlash, Clock, Inbox, LoaderCircle, RotateCw, X } from "lucide-react";
import { type ComponentProps, type ReactNode, useId } from "react";
import { Link, useNavigate } from "react-router-dom";
import type { ApiError } from "@/services/api";
import { cn, title } from "@/lib/utils";
import { Button } from "./button";

export { Button };

export function Page({ title: t, lede, actions, children, wide }: { title: ReactNode; lede?: ReactNode; actions?: ReactNode; children: ReactNode; wide?: boolean }) {
  return (
    <div className={cn("animate-rise mx-auto w-full px-4 pb-16 pt-6 sm:px-8", wide ? "max-w-[1680px]" : "max-w-[1320px]")}>
      <header className="mb-6 flex flex-wrap items-end justify-between gap-x-6 gap-y-3">
        <div className="min-w-0">
          <h1 className="text-[26px] font-semibold leading-tight">{t}</h1>
          {lede && <p className="mt-1 max-w-[68ch] text-ink-2">{lede}</p>}
        </div>
        {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
      </header>
      {children}
    </div>
  );
}
export const Panel = ({ className, ...p }: ComponentProps<"section">) => <section className={cn("rounded-xl border border-line bg-panel shadow-(--shadow)", className)} {...p} />;
export function Section({ title: t, note, actions, children, className, flush }: { title?: ReactNode; note?: ReactNode; actions?: ReactNode; children: ReactNode; className?: string; flush?: boolean }) {
  return (
    <Panel className={cn("min-w-0", className)}>
      {t && (
        <div className="flex flex-wrap items-center justify-between gap-2 px-5 pb-1 pt-4">
          <div><h2 className="text-[15px] font-semibold">{t}</h2>{note && <p className="text-xs text-ink-3">{note}</p>}</div>
          {actions && <div className="flex items-center gap-2">{actions}</div>}
        </div>
      )}
      <div className={flush ? "pt-2" : "p-5 pt-3"}>{children}</div>
    </Panel>
  );
}

const TONES = { good: "bg-good-soft text-good", warn: "bg-warn-soft text-warn", bad: "bg-bad-soft text-bad", accent: "bg-accent-soft text-accent", plain: "bg-hover text-ink-2" };
export type Tone = keyof typeof TONES;
export const Badge = ({ tone = "plain", className, children }: { tone?: Tone; className?: string; children: ReactNode }) => (
  <span className={cn("inline-flex items-center gap-1 whitespace-nowrap rounded-md px-1.5 py-0.5 text-[11.5px] font-medium leading-4", TONES[tone], className)}>{children}</span>
);
const STATUS: Record<string, [Tone, typeof Check]> = {
  completed: ["good", Check], ready: ["good", Check], connected: ["good", Check], healthy: ["good", Check], ok: ["good", Check], active: ["good", Check], approved: ["good", Check], delivered: ["good", Check], improved: ["good", Check],
  failed: ["bad", AlertCircle], error: ["bad", AlertCircle], unhealthy: ["bad", AlertCircle], denied: ["bad", CircleSlash], rejected: ["bad", CircleSlash], regressed: ["bad", AlertCircle],
  running: ["accent", LoaderCircle], processing: ["accent", LoaderCircle], retrying: ["accent", RotateCw], queued: ["plain", CircleDashed],
  waiting_approval: ["warn", Clock], waiting: ["warn", Clock], pending: ["warn", Clock], inconclusive: ["warn", Clock],
};
export function Status({ value, label }: { value: string; label?: string }) {
  const [tone, Icon] = STATUS[value] ?? ["plain", CircleDashed];
  return <Badge tone={tone}><Icon className={cn("size-3", (value === "running" || value === "processing") && "animate-spin")} />{label ?? title(value)}</Badge>;
}

export function Stat({ label, value, note, tone, to }: { label: string; value: ReactNode; note?: ReactNode; tone?: "good" | "bad"; to?: string }) {
  const body = (
    <>
      <div className="text-xs text-ink-2">{label}</div>
      <div className={cn("mt-0.5 text-[25px] font-semibold leading-8 tracking-[-0.02em]", tone === "bad" && "text-bad", tone === "good" && "text-good")}>{value}</div>
      {note && <div className="mt-0.5 text-xs text-ink-3">{note}</div>}
    </>
  );
  const c = "block min-w-0 px-5 py-4";
  return to ? <Link to={to} className={cn(c, "transition-colors hover:bg-hover")}>{body}</Link> : <div className={c}>{body}</div>;
}
export const StatRow = ({ children, className }: { children: ReactNode; className?: string }) => (
  <Panel className={cn("grid divide-line overflow-hidden max-lg:grid-cols-2 lg:grid-flow-col lg:auto-cols-fr lg:grid-cols-none lg:divide-x", className)}>{children}</Panel>
);

const control = "w-full rounded-lg border border-line-strong bg-panel px-3 text-[13px] text-ink placeholder:text-ink-3 transition-colors focus:border-accent focus:outline-none focus:ring-3 focus:ring-accent-soft disabled:opacity-50";
export const Input = ({ className, ...p }: ComponentProps<"input">) => <input className={cn(control, "h-8.5", className)} {...p} />;
export const Textarea = ({ className, ...p }: ComponentProps<"textarea">) => <textarea className={cn(control, "min-h-20 py-2 leading-relaxed", className)} {...p} />;
export const Select = ({ className, ...p }: ComponentProps<"select">) => <select className={cn(control, "h-8.5 pr-7", className)} {...p} />;
export function Field({ label, hint, children, className }: { label: string; hint?: ReactNode; children: ReactNode; className?: string }) {
  return <label className={cn("block", className)}><span className="mb-1 block text-xs font-medium text-ink-2">{label}</span>{children}{hint && <span className="mt-1 block text-xs text-ink-3">{hint}</span>}</label>;
}
export function Toggle({ checked, onChange, label, hint, disabled }: { checked: boolean; onChange: (v: boolean) => void; label: string; hint?: string; disabled?: boolean }) {
  const id = useId();
  return (
    <div className="flex items-start justify-between gap-4 py-1.5">
      <label htmlFor={id} className="min-w-0"><span className="block text-[13px]">{label}</span>{hint && <span className="block text-xs text-ink-3">{hint}</span>}</label>
      <S.Root id={id} checked={checked} onCheckedChange={onChange} disabled={disabled} className="relative mt-0.5 h-5 w-8.5 shrink-0 rounded-full bg-line-strong transition-colors data-[state=checked]:bg-accent disabled:opacity-50">
        <S.Thumb className="block size-4 translate-x-0.5 rounded-full bg-white shadow-sm transition-transform data-[state=checked]:translate-x-4" />
      </S.Root>
    </div>
  );
}
export function Chips({ options, value, onChange }: { options: { value: string; label?: string; hint?: string }[]; value: string[]; onChange: (v: string[]) => void }) {
  return (
    <div className="flex flex-wrap gap-1.5">
      {options.map((o) => {
        const on = value.includes(o.value);
        return (
          <button type="button" key={o.value} title={o.hint} aria-pressed={on} onClick={() => onChange(on ? value.filter((v) => v !== o.value) : [...value, o.value])}
            className={cn("rounded-md border px-2 py-1 text-xs transition-colors", on ? "border-accent bg-accent-soft text-accent" : "border-line-strong text-ink-2 hover:bg-hover")}>
            {o.label ?? o.value}
          </button>
        );
      })}
    </div>
  );
}

export function Modal({ open, onClose, title: t, children, footer, wide }: { open: boolean; onClose: () => void; title: string; children: ReactNode; footer?: ReactNode; wide?: boolean }) {
  return (
    <D.Root open={open} onOpenChange={(o) => !o && onClose()}>
      <D.Portal>
        <D.Overlay className="fixed inset-0 z-40 bg-black/35" />
        <D.Content aria-describedby={undefined} className={cn("animate-rise fixed left-1/2 top-[8vh] z-50 flex max-h-[84vh] w-[calc(100vw-32px)] -translate-x-1/2 flex-col rounded-2xl border border-line bg-raised shadow-(--shadow-pop)", wide ? "max-w-3xl" : "max-w-lg")}>
          <div className="flex items-center justify-between px-5 pb-2 pt-4">
            <D.Title className="text-base font-semibold">{t}</D.Title>
            <D.Close asChild><Button variant="ghost" size="icon" aria-label="Close"><X className="size-4" /></Button></D.Close>
          </div>
          <div className="min-h-0 flex-1 space-y-4 overflow-y-auto px-5 py-2">{children}</div>
          {footer && <div className="flex justify-end gap-2 px-5 pb-4 pt-3">{footer}</div>}
        </D.Content>
      </D.Portal>
    </D.Root>
  );
}
export function Tabs({ value, onChange, items }: { value: string; onChange: (v: string) => void; items: { value: string; label: ReactNode }[] }) {
  return (
    <T.Root value={value} onValueChange={onChange}>
      <T.List className="mb-5 flex gap-5 overflow-x-auto border-b border-line">
        {items.map((i) => (
          <T.Trigger key={i.value} value={i.value} className="-mb-px whitespace-nowrap border-b-2 border-transparent pb-2 text-[13px] text-ink-2 transition-colors hover:text-ink data-[state=active]:border-ink data-[state=active]:font-medium data-[state=active]:text-ink">{i.label}</T.Trigger>
        ))}
      </T.List>
    </T.Root>
  );
}

export interface Col<R> { head: string; cell: (r: R) => ReactNode; right?: boolean; className?: string }
export function Table<R>({ cols, rows, keyOf, onRow, to, empty = "Nothing here yet.", dense }: { cols: Col<R>[]; rows?: R[]; keyOf: (r: R, i: number) => string; onRow?: (r: R) => void; to?: (r: R) => string; empty?: ReactNode; dense?: boolean }) {
  const nav = useNavigate();
  const go = to ? (r: R) => nav(to(r)) : onRow;
  if (!rows) return <Loading />;
  if (!rows.length) return <Empty>{empty}</Empty>;
  return (
    <div className="overflow-x-auto">
      <table className="w-full border-collapse text-[13px]">
        <thead><tr className="border-b border-line text-left text-xs text-ink-3">{cols.map((c) => <th key={c.head} className={cn("whitespace-nowrap px-3 py-2 font-medium first:pl-5 last:pr-5", c.right && "text-right")}>{c.head}</th>)}</tr></thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={keyOf(r, i)} tabIndex={go ? 0 : undefined} onClick={go && (() => go(r))} onKeyDown={go && ((e) => e.key === "Enter" && go(r))}
              className={cn("border-b border-line last:border-0", go && "cursor-pointer transition-colors hover:bg-hover")}>
              {cols.map((c) => <td key={c.head} className={cn("px-3 align-middle first:pl-5 last:pr-5", dense ? "py-1.5" : "py-2.5", c.right && "tnum whitespace-nowrap text-right", c.className)}>{c.cell(r)}</td>)}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
export function Pager({ meta, page, onPage }: { meta?: { total?: number; page_size?: number }; page: number; onPage: (p: number) => void }) {
  const pages = Math.ceil((meta?.total ?? 0) / (meta?.page_size ?? 25));
  if (pages < 2) return null;
  return (
    <div className="tnum flex items-center justify-end gap-2 px-5 py-3 text-xs text-ink-3">
      <span>{page} of {pages}</span>
      <Button size="sm" disabled={page <= 1} onClick={() => onPage(page - 1)}>Previous</Button>
      <Button size="sm" disabled={page >= pages} onClick={() => onPage(page + 1)}>Next</Button>
    </div>
  );
}
export const Loading = ({ label = "Loading" }: { label?: string }) => <div role="status" className="flex items-center justify-center gap-2 py-12 text-ink-3"><LoaderCircle className="size-4 animate-spin" />{label}</div>;
export const Empty = ({ children, action }: { children: ReactNode; action?: ReactNode }) => (
  <div className="flex flex-col items-center gap-2 px-6 py-12 text-center text-ink-3"><Inbox className="size-5" strokeWidth={1.5} /><div className="max-w-sm">{children}</div>{action}</div>
);
export function ErrorNote({ error, retry }: { error: ApiError | Error; retry?: () => void }) {
  const e = error as ApiError;
  return (
    <div role="alert" className="flex items-start gap-3 rounded-xl bg-bad-soft px-4 py-3 text-bad">
      <AlertCircle className="mt-0.5 size-4 shrink-0" />
      <div className="min-w-0 flex-1"><div className="font-medium">{e.message}</div>{e.requestId && <div className="font-mono text-xs opacity-75">Request {e.requestId}</div>}</div>
      {retry && <Button size="sm" onClick={retry}>Try again</Button>}
    </div>
  );
}
export const Code = ({ children, className }: { children: ReactNode; className?: string }) => <pre className={cn("overflow-x-auto whitespace-pre-wrap break-words rounded-lg bg-sunken px-3.5 py-3 font-mono text-xs leading-relaxed text-ink-2", className)}>{children}</pre>;
export const KV = ({ items }: { items: [string, ReactNode][] }) => (
  <dl className="grid grid-cols-[auto_1fr] gap-x-6 gap-y-1.5 text-[13px]">{items.map(([k, v]) => <div key={k} className="contents"><dt className="text-ink-3">{k}</dt><dd className="min-w-0 break-words">{v}</dd></div>)}</dl>
);
export function Meter({ value, label }: { value: number; label?: string }) {
  return <div className="flex items-center gap-2"><div className="h-1.5 min-w-12 flex-1 overflow-hidden rounded-full bg-hover"><div className="h-full rounded-full bg-accent" style={{ width: `${Math.max(0, Math.min(1, value)) * 100}%` }} /></div>{label && <span className="tnum text-xs text-ink-2">{label}</span>}</div>;
}
