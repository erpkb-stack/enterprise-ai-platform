"""Typed insights. Every statement declares how it was obtained and carries the evidence to check it."""

from __future__ import annotations

import re
from typing import Any

from app.analytics import stats
from app.core.errors import AppError
from app.models.base import ChatMessage, ChatRequest
from app.models.gateway import CallContext, gateway

FACT, METRIC, ESTIMATE = "retrieved_fact", "calculated_metric", "statistical_estimate"
INTERPRETATION, RECOMMENDATION = "model_interpretation", "recommendation"


def fmt(v: Any) -> str:
    if isinstance(v, float | int) and not isinstance(v, bool):
        if abs(v) >= 1000:
            return f"{v:,.0f}"
        return f"{v:,.2f}".rstrip("0").rstrip(".")
    return str(v)


def label(v: Any, column: str) -> str:
    """2026-04-01 in a quarter column reads as Q2 2026."""
    m = re.fullmatch(r"(\d{4})-(\d{2})-01", str(v))
    if m and "quarter" in column.lower():
        return f"Q{(int(m.group(2)) - 1) // 3 + 1} {m.group(1)}"
    return str(v)[:40]


def chart_for(columns: list[str], rows: list[list[Any]], kinds: dict[str, list[str]]) -> dict[str, Any] | None:
    if len(rows) < 2 or not kinds["numeric"]:
        return None
    if kinds["time"]:
        x = kinds["time"][0]
        if kinds["category"] and len({r[columns.index(kinds["category"][0])] for r in rows}) <= 8 and \
                len({r[columns.index(x)] for r in rows}) < len(rows):
            return {"type": "line", "x": x, "y": kinds["numeric"][:1], "series": kinds["category"][0]}
        # Few periods compare better as bars; many read better as a line.
        return {"type": "line" if len(rows) > 8 else "bar", "x": x, "y": kinds["numeric"][:1]}
    if kinds["category"] and len(rows) <= 40:
        return {"type": "hbar" if len(rows) > 6 else "bar", "x": kinds["category"][0], "y": kinds["numeric"][:1]}
    if len(kinds["numeric"]) >= 2:
        return {"type": "scatter", "x": kinds["numeric"][0], "y": kinds["numeric"][1:2]}
    return None


def analyze(columns: list[str], rows: list[list[Any]]) -> dict[str, Any]:
    kinds = stats.classify_columns(columns, rows)
    insights: list[dict[str, Any]] = []
    summary: dict[str, Any] = {}

    def add(kind: str, text: str, **evidence: Any) -> None:
        insights.append({"kind": kind, "text": text, "evidence": evidence})

    if not rows:
        add(FACT, "The query returned no rows.", rows=[])
        return {"columns": kinds, "summary": {}, "insights": insights, "chart": None}
    time_col = kinds["time"][0] if kinds["time"] else None
    for m in kinds["numeric"][:4]:
        vals = [float(r[columns.index(m)]) for r in rows if r[columns.index(m)] is not None]
        if vals:
            summary[m] = stats.describe(vals)
    if kinds["numeric"]:
        m = kinds["numeric"][0]
        mi = columns.index(m)
        data = [(i, r) for i, r in enumerate(rows) if r[mi] is not None]
        label_col = time_col or (kinds["category"][0] if kinds["category"] else None)
        li = columns.index(label_col) if label_col else None
        raw = [str(r[li]) if li is not None else f"row {i + 1}" for i, r in data]
        labels = [label(v, label_col or "") for v in raw]
        vals = [float(r[mi]) for _, r in data]
        single_series = time_col and len(set(labels)) == len(labels)
        if vals and len(vals) > 1:
            hi, lo = max(range(len(vals)), key=vals.__getitem__), min(range(len(vals)), key=vals.__getitem__)
            add(FACT, f"Highest {m}: {labels[hi]} at {fmt(vals[hi])}. Lowest: {labels[lo]} at {fmt(vals[lo])}.",
                rows=[data[hi][0], data[lo][0]], column=m)
            total = sum(vals)
            if not time_col and total and min(vals) >= 0:
                add(METRIC, f"{labels[hi]} accounts for {vals[hi] / total:.1%} of the {fmt(total)} shown.",
                    formula=f"max({m}) / sum({m})", inputs={"max": vals[hi], "sum": total}, rows=[data[hi][0]])
        elif vals:
            add(FACT, f"{m} is {fmt(vals[0])}.", rows=[0], column=m)
        if single_series and len(vals) >= 2:
            order = sorted(range(len(vals)), key=lambda i: raw[i])
            labels, vals = [labels[i] for i in order], [vals[i] for i in order]
            idx = [data[i][0] for i in order]
            for i, c in enumerate(stats.changes(labels, vals)):
                if c["percent"] is not None and len(vals) <= 13:
                    add(METRIC, f"{m} {'rose' if c['percent'] >= 0 else 'fell'} {abs(c['percent']):.1f}% from {c['from']} to "
                                f"{c['to']} ({fmt(vals[i])} to {fmt(vals[i + 1])}).",
                        formula="(current - previous) / previous", inputs={"previous": vals[i], "current": vals[i + 1]},
                        rows=[idx[i], idx[i + 1]])
            odd = stats.unusual_changes(labels, vals)
            for c in odd:
                add(ESTIMATE, f"The {c['percent']:+.1f}% move from {c['from']} to {c['to']} is unusual: the other changes have a "
                              f"typical size of {c['typical_percent']:.1f}%. With {len(vals)} periods this is indicative, "
                              f"not statistically conclusive.",
                    method="change exceeds 10% and twice the lower median absolute change of the others", n=len(vals), detail=c)
            for o in stats.robust_outliers(vals):
                add(ESTIMATE, f"{labels[o['index']]} is an outlier for {m} (modified z-score {o['z']:.1f}).",
                    method="median absolute deviation, threshold 3.5", n=len(vals), rows=[idx[o["index"]]], detail=o)
            if not odd and len(vals) >= 3:
                add(ESTIMATE, f"No unusual period-to-period change in {m} was detected across {len(vals)} periods.",
                    method="change exceeds 10% and twice the lower median absolute change of the others", n=len(vals))
            t = stats.trend(vals)
            if t:
                sig = abs(t["t"]) > stats.t95(t["n"] - 2)
                add(ESTIMATE, f"Linear trend: {fmt(t['slope'])} per period (R² {t['r2']:.2f}), "
                              f"{'significant' if sig else 'not significant'} at 95% with n={t['n']}.",
                    method="ordinary least squares", detail=t)
            if f := stats.forecast(vals, 1):
                add(ESTIMATE, f"Next period estimate {fmt(f[0]['estimate'])} "
                              f"(95% interval {fmt(f[0]['low'])} to {fmt(f[0]['high'])}).",
                    method="linear extrapolation with prediction interval", detail=f[0])
        for c in stats.correlations(columns, rows, kinds["numeric"])[:2]:
            if abs(c["r"]) >= 0.5:
                add(ESTIMATE, f"{c['a']} and {c['b']} correlate at r={c['r']:.2f} (95% CI {c['low']:.2f} to {c['high']:.2f}, "
                              f"n={c['n']}). Correlation does not establish cause.", method="Pearson, Fisher interval", detail=c)
    return {"columns": kinds, "summary": summary, "insights": insights, "chart": chart_for(columns, rows, kinds)}


def _numbers(text: str) -> set[str]:
    return {re.sub(r"[,$]", "", n).rstrip(".").removesuffix(".0") for n in re.findall(r"\$?\d[\d,]*(?:\.\d+)?", text)}


async def interpret(ctx: CallContext, question: str, insights: list[dict[str, Any]], model: str) -> list[dict[str, Any]]:
    """Ask a model to explain computed facts. Any sentence with a number the facts do not contain is discarded."""
    facts = "\n".join(f"- {i['text']}" for i in insights[:9])
    req = ChatRequest([
        ChatMessage("system", "You explain computed facts to an executive. Use only the facts given. Do not invent causes or numbers."),
        ChatMessage("user", f"Question: {question}\nFacts:\n{facts}\n\nWrite two lines.\nMeaning: one sentence on what the facts "
                            f"mean.\nNext: one sentence recommending what to check next.")], max_tokens=110)
    try:
        res = await gateway.chat(ctx, req, model=model)
    except AppError as exc:
        return [{"kind": INTERPRETATION, "text": "No model interpretation is available for this result.",
                 "evidence": {"error": exc.code, "unavailable": True}}]
    allowed = _numbers(facts) | _numbers(question) | {str(n) for n in range(0, 5)}
    out: list[dict[str, Any]] = []
    for label, kind in (("meaning", INTERPRETATION), ("next", RECOMMENDATION)):
        m = re.search(rf"\**{label}\**\s*:\**\s*(.+?)(?=\n\s*\**(?:meaning|next)\**\s*:|\Z)", res.text, re.I | re.S)
        if not m:
            continue
        kept, dropped = [], []
        for sent in re.split(r"(?<=[.!?])\s+", m.group(1).strip()):
            (kept if _numbers(sent) <= allowed else dropped).append(sent.strip())
        if kept:
            out.append({"kind": kind, "text": " ".join(kept), "evidence": {
                "model": res.model, "provider": res.provider, "based_on": list(range(min(9, len(insights)))),
                "discarded_unsupported": dropped}})
        elif dropped:
            out.append({"kind": kind, "text": "The model's statement was withheld because it cited figures not in the data.",
                        "evidence": {"model": res.model, "provider": res.provider, "discarded_unsupported": dropped,
                                     "unavailable": True}})
    return out
