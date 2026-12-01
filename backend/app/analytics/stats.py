"""Deterministic statistics. No model output is involved in any number produced here."""

from __future__ import annotations

import math
import re
from typing import Any

import numpy as np

_TIME = re.compile(r"(^|_)(date|day|week|month|quarter|year|period|ts|time)($|_)", re.I)


def classify_columns(columns: list[str], rows: list[list[Any]]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {"time": [], "numeric": [], "category": []}
    for i, c in enumerate(columns):
        vals = [r[i] for r in rows if r[i] is not None]
        is_num = bool(vals) and all(isinstance(v, int | float) and not isinstance(v, bool) for v in vals)
        looks_time = bool(vals) and all(isinstance(v, str) and re.match(r"^\d{4}-(\d{2}|Q[1-4])", v) for v in vals)
        if looks_time or (_TIME.search(c) and not is_num):
            out["time"].append(c)
        elif is_num and _TIME.search(c) and all(float(v).is_integer() and abs(v) < 3000 for v in vals):
            out["category"].append(c)
        elif is_num:
            out["numeric"].append(c)
        else:
            out["category"].append(c)
    return out


def describe(values: list[float]) -> dict[str, float]:
    a = np.array(values, dtype=float)
    q = np.percentile(a, [25, 50, 75])
    return {"count": int(a.size), "sum": float(a.sum()), "mean": float(a.mean()),
            "std": float(a.std(ddof=1)) if a.size > 1 else 0.0, "min": float(a.min()), "q1": float(q[0]),
            "median": float(q[1]), "q3": float(q[2]), "max": float(a.max())}


def changes(labels: list[str], values: list[float]) -> list[dict[str, Any]]:
    out = []
    for i in range(1, len(values)):
        prev, cur = values[i - 1], values[i]
        out.append({"from": labels[i - 1], "to": labels[i], "absolute": cur - prev,
                    "percent": (cur - prev) / abs(prev) * 100 if prev else None})
    return out


def robust_outliers(values: list[float], threshold: float = 3.5) -> list[dict[str, Any]]:
    """Modified z-score (median/MAD). Needs at least 8 points; fewer cannot support the claim."""
    if len(values) < 8:
        return []
    a = np.array(values, dtype=float)
    med = float(np.median(a))
    mad = float(np.median(np.abs(a - med)))
    scale = mad / 0.6745 if mad else float(np.mean(np.abs(a - med))) * 1.2533
    if not scale:
        return []
    return [{"index": i, "value": float(v), "z": float((v - med) / scale)} for i, v in enumerate(a)
            if abs((v - med) / scale) > threshold]


def unusual_changes(labels: list[str], values: list[float]) -> list[dict[str, Any]]:
    """For short series: a change is unusual when it exceeds 10% and twice the lower median of the other changes."""
    ch = [c for c in changes(labels, values) if c["percent"] is not None]
    out = []
    for i, c in enumerate(ch):
        others = [abs(o["percent"]) for j, o in enumerate(ch) if j != i]
        # Lower median: a drop and its rebound are adjacent, and must not mask each other as "typical".
        typical = float(sorted(others)[(len(others) - 1) // 2]) if others else 0.0
        if abs(c["percent"]) >= 10 and (not others or abs(c["percent"]) > 2 * max(typical, 2.5)):
            out.append({**c, "typical_percent": typical})
    return out


def trend(values: list[float]) -> dict[str, float] | None:
    n = len(values)
    if n < 4:
        return None
    x, y = np.arange(n, dtype=float), np.array(values, dtype=float)
    slope, intercept = np.polyfit(x, y, 1)
    resid = y - (slope * x + intercept)
    ss_tot = float(((y - y.mean()) ** 2).sum())
    r2 = 1 - float((resid**2).sum()) / ss_tot if ss_tot else 0.0
    se = math.sqrt(float((resid**2).sum()) / (n - 2) / float(((x - x.mean()) ** 2).sum())) if n > 2 else 0.0
    return {"slope": float(slope), "intercept": float(intercept), "r2": r2, "t": float(slope / se) if se else math.inf, "n": n}


_T95 = {1: 12.71, 2: 4.30, 3: 3.18, 4: 2.78, 5: 2.57, 6: 2.45, 8: 2.31, 10: 2.23, 15: 2.13, 20: 2.09, 30: 2.04}


def t95(df: int) -> float:
    return next((v for k, v in sorted(_T95.items()) if df <= k), 1.96)


def forecast(values: list[float], periods: int = 1) -> list[dict[str, float]] | None:
    """Linear extrapolation with a 95% prediction interval. Declines below six points."""
    t = trend(values)
    if t is None or len(values) < 6:
        return None
    n = len(values)
    x, y = np.arange(n, dtype=float), np.array(values, dtype=float)
    resid = y - (t["slope"] * x + t["intercept"])
    s = math.sqrt(float((resid**2).sum()) / (n - 2))
    sxx = float(((x - x.mean()) ** 2).sum())
    out = []
    for h in range(1, periods + 1):
        xh = n - 1 + h
        mid = t["slope"] * xh + t["intercept"]
        half = t95(n - 2) * s * math.sqrt(1 + 1 / n + (xh - x.mean()) ** 2 / sxx)
        out.append({"step": h, "estimate": mid, "low": mid - half, "high": mid + half})
    return out


def correlations(columns: list[str], rows: list[list[Any]], numeric: list[str]) -> list[dict[str, Any]]:
    out = []
    idx = {c: columns.index(c) for c in numeric}
    for i, a in enumerate(numeric):
        for b in numeric[i + 1:]:
            pairs = [(r[idx[a]], r[idx[b]]) for r in rows if r[idx[a]] is not None and r[idx[b]] is not None]
            if len(pairs) < 8:
                continue
            x, y = np.array(pairs, dtype=float).T
            if x.std() and y.std():
                r = float(np.corrcoef(x, y)[0, 1])
                # Fisher z interval
                z, se = math.atanh(max(-0.999999, min(0.999999, r))), 1 / math.sqrt(len(pairs) - 3)
                out.append({"a": a, "b": b, "r": r, "n": len(pairs), "low": math.tanh(z - 1.96 * se),
                            "high": math.tanh(z + 1.96 * se)})
    return sorted(out, key=lambda c: -abs(c["r"]))
