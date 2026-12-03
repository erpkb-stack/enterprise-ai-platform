import { type ReactNode } from "react";
import { Mark } from "@/layouts/AppLayout";

const LAYERS = ["Experience", "API and identity", "Agent platform", "Intelligence", "Data infrastructure", "Operations"];
/** The frame every signed-out page shares. */
export function AuthShell({ title, lede, children }: { title: string; lede?: ReactNode; children: ReactNode }) {
  return (
    <div className="grid min-h-screen lg:grid-cols-[1fr_1.1fr]">
      <main className="flex items-center justify-center bg-panel px-6 py-12">
        <div className="w-full max-w-[340px]">
          <Mark className="size-9" />
          <h1 className="mt-6 text-[28px] font-semibold leading-tight">{title}</h1>
          {lede && <p className="mt-1 text-ink-2">{lede}</p>}
          {children}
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
