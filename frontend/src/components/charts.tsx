import { useMemo, useState, type ReactNode } from "react";
import { Bar, BarChart, CartesianGrid, Line, LineChart, ResponsiveContainer, Scatter, ScatterChart, Tooltip, XAxis, YAxis } from "recharts";
import { Button, Empty } from "@/components/ui";
import { compact, num, period, title } from "@/lib/utils";

const COLORS = ["var(--s1)", "var(--s2)", "var(--s3)", "var(--s4)", "var(--s5)"];
export interface Series { key: string; label: string; color?: number }
interface Props { data: any[]; x: string; series: Series[]; height?: number; fmtX?: (v: any) => string; fmtY?: (v: any) => string; stacked?: boolean }

function Tip({ active, payload, label, fmtX, fmtY }: any) {
  if (!active || !payload?.length) return null;
  return (
    <div className="rounded-lg border border-line bg-raised px-3 py-2 text-xs shadow-(--shadow-pop)">
      <div className="mb-1 text-ink-3">{fmtX(label)}</div>
      {payload.map((p: any) => (
        <div key={p.name} className="flex items-center gap-2"><span className="size-2 rounded-full" style={{ background: p.color ?? p.fill }} /><span className="text-ink-2">{p.name}</span><span className="tnum ml-auto pl-4 font-medium">{fmtY(p.value)}</span></div>
      ))}
    </div>
  );
}
export const Legend = ({ series }: { series: Series[] }) =>
  series.length < 2 ? null : (
    <div className="mb-2 flex flex-wrap gap-x-4 gap-y-1 text-xs text-ink-2">
      {series.map((s, i) => <span key={s.key} className="flex items-center gap-1.5"><span className="size-2 rounded-full" style={{ background: COLORS[s.color ?? i] }} />{s.label}</span>)}
    </div>
  );
const axis = { tickLine: false, axisLine: false, tickMargin: 8 } as const;
const grid = <CartesianGrid vertical={false} stroke="var(--line)" />;

export function Lines({ data, x, series, height = 220, fmtX = String, fmtY = (v) => compact(v) }: Props) {
  return (
    <>
      <Legend series={series} />
      <ResponsiveContainer width="100%" height={height}>
        <LineChart data={data} margin={{ left: 0, right: 12, top: 6 }}>
          {grid}
          <XAxis dataKey={x} {...axis} tickFormatter={fmtX} minTickGap={36} />
          <YAxis {...axis} width={62} tickFormatter={fmtY} />
          <Tooltip content={<Tip fmtX={fmtX} fmtY={fmtY} />} cursor={{ stroke: "var(--line-strong)" }} isAnimationActive={false} />
          {series.map((s, i) => <Line key={s.key} dataKey={s.key} name={s.label} stroke={COLORS[s.color ?? i]} strokeWidth={2} dot={data.length < 14 ? { r: 3, strokeWidth: 0, fill: COLORS[s.color ?? i] } : false} activeDot={{ r: 4, stroke: "var(--panel)", strokeWidth: 2 }} isAnimationActive={false} />)}
        </LineChart>
      </ResponsiveContainer>
    </>
  );
}
export function Bars({ data, x, series, height = 220, fmtX = String, fmtY = (v) => compact(v), stacked, horizontal }: Props & { horizontal?: boolean }) {
  const h = horizontal ? Math.max(height, data.length * 30 + 30) : height;
  return (
    <>
      <Legend series={series} />
      <ResponsiveContainer width="100%" height={h}>
        <BarChart data={data} layout={horizontal ? "vertical" : "horizontal"} margin={{ left: horizontal ? 8 : 0, right: 16, top: 6 }} barCategoryGap="28%" barGap={2}>
          {horizontal ? <CartesianGrid horizontal={false} stroke="var(--line)" /> : grid}
          {horizontal ? <XAxis type="number" {...axis} tickFormatter={fmtY} /> : <XAxis dataKey={x} {...axis} tickFormatter={fmtX} minTickGap={8} />}
          {horizontal ? <YAxis type="category" dataKey={x} {...axis} width={130} tickFormatter={fmtX} /> : <YAxis {...axis} width={62} tickFormatter={fmtY} />}
          <Tooltip content={<Tip fmtX={fmtX} fmtY={fmtY} />} cursor={{ fill: "var(--hover)" }} isAnimationActive={false} />
          {series.map((s, i) => <Bar key={s.key} dataKey={s.key} name={s.label} fill={COLORS[s.color ?? i]} maxBarSize={44} stackId={stacked ? "a" : undefined} radius={horizontal ? [0, 4, 4, 0] : [4, 4, 0, 0]} stroke={stacked ? "var(--panel)" : undefined} strokeWidth={stacked ? 1 : 0} isAnimationActive={false} />)}
        </BarChart>
      </ResponsiveContainer>
    </>
  );
}

/** Charts a query result by its server-chosen form, with a table one click away. */
export function ResultView({ columns, rows, chart, extra }: { columns: string[]; rows: any[][]; chart: any; extra?: ReactNode }) {
  const [table, setTable] = useState(!chart);
  const data = useMemo(() => rows.map((r) => Object.fromEntries(columns.map((c, i) => [c, r[i]]))), [rows, columns]);
  const pivot = useMemo(() => {
    if (!chart?.series) return null;
    const keys = [...new Set(data.map((d) => String(d[chart.series])))].slice(0, 5);
    const by = new Map<string, any>();
    for (const d of data) { const k = String(d[chart.x]); by.set(k, { ...(by.get(k) ?? { [chart.x]: d[chart.x] }), [String(d[chart.series])]: d[chart.y[0]] }); }
    return { data: [...by.values()], series: keys.map((k) => ({ key: k, label: k })) };
  }, [data, chart]);
  if (!rows.length) return <Empty>The query returned no rows.</Empty>;
  const f = (v: any) => (typeof v === "number" ? compact(v) : String(v));
  return (
    <div>
      <div className="mb-3 flex items-center gap-2">
        {chart && <><Button size="sm" variant={table ? "ghost" : "secondary"} onClick={() => setTable(false)}>Chart</Button><Button size="sm" variant={table ? "secondary" : "ghost"} onClick={() => setTable(true)}>Table</Button></>}
        {chart && !table && <span className="text-xs text-ink-3">{title(chart.y[0])} by {title(chart.x).toLowerCase()}</span>}
        <div className="ml-auto flex gap-2">{extra}</div>
      </div>
      {table || !chart ? (
        <div className="max-h-96 overflow-auto rounded-lg border border-line">
          <table className="w-full text-[13px]">
            <thead className="sticky top-0 bg-panel"><tr className="border-b border-line text-left text-xs text-ink-3">{columns.map((c) => <th key={c} className="px-3 py-2 font-medium">{title(c)}</th>)}</tr></thead>
            <tbody>{rows.slice(0, 500).map((r, i) => <tr key={i} className="border-b border-line last:border-0">{r.map((v, k) => <td key={k} className={`px-3 py-1.5 ${typeof v === "number" ? "tnum text-right" : ""}`}>{typeof v === "number" ? num(v, 2) : period(v ?? "–", columns[k])}</td>)}</tr>)}</tbody>
          </table>
        </div>
      ) : chart.type === "scatter" ? (
        <ResponsiveContainer width="100%" height={280}>
          <ScatterChart margin={{ left: 0, right: 12, top: 6 }}><CartesianGrid stroke="var(--line)" /><XAxis type="number" dataKey={chart.x} name={title(chart.x)} {...axis} /><YAxis type="number" dataKey={chart.y[0]} name={title(chart.y[0])} {...axis} width={56} /><Tooltip content={<Tip fmtX={() => ""} fmtY={(v: any) => num(v, 2)} />} /><Scatter data={data} fill="var(--s1)" fillOpacity={0.75} isAnimationActive={false} /></ScatterChart>
        </ResponsiveContainer>
      ) : chart.type === "line" ? (
        <Lines data={pivot?.data ?? data} x={chart.x} series={pivot?.series ?? [{ key: chart.y[0], label: title(chart.y[0]) }]} height={280} fmtX={(v) => period(v, chart.x)} fmtY={f} />
      ) : (
        <Bars data={data} x={chart.x} series={[{ key: chart.y[0], label: title(chart.y[0]) }]} height={280} horizontal={chart.type === "hbar"} fmtX={(v) => period(v, chart.x)} fmtY={f} />
      )}
    </div>
  );
}
