from __future__ import annotations

from typing import Any

import numpy as np

from app.evaluations.metrics import LOWER_IS_BETTER


def summarize(values: list[float]) -> dict[str, float]:
    a = np.array(values, dtype=float)
    rng = np.random.default_rng(7)
    boots = rng.choice(a, size=(2000, a.size), replace=True).mean(axis=1) if a.size > 1 else np.array([a.mean()])
    lo, hi = np.percentile(boots, [2.5, 97.5])
    return {"mean": float(a.mean()), "n": int(a.size), "ci_low": float(lo), "ci_high": float(hi)}


def percentiles(values: list[float]) -> dict[str, float]:
    if not values:
        return {}
    p = np.percentile(np.array(values, dtype=float), [50, 95, 99])
    return {"p50": float(p[0]), "p95": float(p[1]), "p99": float(p[2])}


def paired_compare(metric: str, base: list[float], cand: list[float], min_effect: float = 0.03) -> dict[str, Any]:
    """Paired bootstrap on per-case differences. 'inconclusive' is a legitimate verdict for a small benchmark."""
    d = np.array(cand, dtype=float) - np.array(base, dtype=float)
    rng = np.random.default_rng(11)
    boots = rng.choice(d, size=(5000, d.size), replace=True).mean(axis=1) if d.size > 1 else np.array([d.mean()])
    lo, hi = (float(x) for x in np.percentile(boots, [2.5, 97.5]))
    sign = -1 if metric in LOWER_IS_BETTER else 1
    good_lo, good_hi = (lo, hi) if sign == 1 else (-hi, -lo)
    mean = float(d.mean())
    if abs(mean) < min_effect and max(abs(lo), abs(hi)) < 2 * min_effect:
        verdict = "unchanged"
    elif good_hi < 0 and abs(mean) >= min_effect:
        verdict = "regressed"
    elif good_lo > 0 and abs(mean) >= min_effect:
        verdict = "improved"
    else:
        verdict = "inconclusive"
    return {"metric": metric, "baseline": float(np.mean(base)), "candidate": float(np.mean(cand)), "difference": mean, "ci_low": lo,
            "ci_high": hi, "n": int(d.size), "verdict": verdict, "wins": int((sign * d > 1e-9).sum()),
            "losses": int((sign * d < -1e-9).sum())}


def weighted_kappa(a: list[int], b: list[int], k: int = 5) -> float:
    """Quadratic-weighted Cohen's kappa."""
    o = np.zeros((k, k))
    for x, y in zip(a, b, strict=True):
        o[x - 1, y - 1] += 1
    w = np.array([[(i - j) ** 2 / (k - 1) ** 2 for j in range(k)] for i in range(k)])
    e = np.outer(o.sum(1), o.sum(0)) / o.sum()
    denom = (w * e).sum()
    return float(1 - (w * o).sum() / denom) if denom else 1.0
