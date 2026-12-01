"""Model routing. Scores eligible models against what the task needs; the priciest model gets no head start."""

from dataclasses import dataclass, field
from typing import Any

from app.database.models import Model, ModelProvider


@dataclass
class TaskProfile:
    complexity: float = 0.3  # 0 trivial .. 1 hard
    context_tokens: int = 0
    max_output: int = 512
    needs: set[str] = field(default_factory=set)  # tools | json | vision
    min_quality: int = 1  # 1..5
    max_latency_ms: float | None = None
    max_cost_usd: float | None = None
    priority: str = "balanced"  # balanced | quality | latency | cost


@dataclass
class ModelStats:
    p50_ms: float | None = None
    success_rate: float | None = None
    samples: int = 0


_WEIGHTS = {  # fit, latency, cost, reliability
    "balanced": (0.40, 0.20, 0.20, 0.20),
    "quality": (0.65, 0.05, 0.05, 0.25),
    "latency": (0.20, 0.50, 0.10, 0.20),
    "cost": (0.20, 0.10, 0.50, 0.20),
}


@dataclass
class Scored:
    model: Model
    provider: ModelProvider
    score: float
    reasons: list[str]
    rejected: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"model_id": self.model.id, "model": self.model.name, "display_name": self.model.display_name,
                "provider": self.provider.kind, "score": round(self.score, 4), "reasons": self.reasons,
                "rejected": self.rejected}


def estimate_cost(model: Model, tokens_in: int, tokens_out: int) -> float | None:
    if model.cost_input_per_m is None or model.cost_output_per_m is None:
        return None
    return tokens_in / 1e6 * model.cost_input_per_m + tokens_out / 1e6 * model.cost_output_per_m


def rank(candidates: list[tuple[Model, ModelProvider]], task: TaskProfile, stats: dict[str, ModelStats],
         open_circuits: set[str], configured: dict[str, bool]) -> list[Scored]:
    out: list[Scored] = []
    wf, wl, wc, wr = _WEIGHTS.get(task.priority, _WEIGHTS["balanced"])
    need_quality = max(task.min_quality, 1 + round(task.complexity * 3))
    for model, provider in candidates:
        st = stats.get(model.id, ModelStats())
        cost = estimate_cost(model, task.context_tokens, task.max_output)
        reject = None
        if not configured.get(provider.id, False):
            reject = "provider not configured"
        elif not (model.enabled and provider.enabled):
            reject = "disabled"
        elif provider.kind == "test_engine":
            reject = "test engine is only used when named explicitly"
        elif "chat" not in model.capabilities:
            reject = "not a chat model"
        elif missing := task.needs - set(model.capabilities):
            reject = f"lacks {', '.join(sorted(missing))}"
        elif task.context_tokens + task.max_output > model.context_window:
            reject = "context does not fit"
        elif model.id in open_circuits:
            reject = "circuit open after repeated failures"
        elif model.quality_tier < task.min_quality:
            reject = f"quality tier {model.quality_tier} below required {task.min_quality}"
        elif task.max_cost_usd is not None and cost is not None and cost > task.max_cost_usd:
            reject = "over cost limit"
        elif task.max_latency_ms and st.samples >= 5 and st.p50_ms and st.p50_ms > task.max_latency_ms:
            reject = "observed latency over limit"
        if reject:
            out.append(Scored(model, provider, 0, [], reject))
            continue
        # Fit peaks when the tier matches the need. Surplus capability is mildly penalised; a shortfall strongly.
        gap = model.quality_tier - need_quality
        fit = max(0.0, 1 - (0.12 * gap if gap >= 0 else 0.35 * -gap))
        latency = 1 / (1 + (st.p50_ms or 4000) / 8000)
        price = 0.5 if cost is None else 1 / (1 + cost * 200)
        reliability = st.success_rate if st.samples >= 5 and st.success_rate is not None else 0.8
        score = wf * fit + wl * latency + wc * price + wr * reliability
        out.append(Scored(model, provider, score, [
            f"task needs tier {need_quality}, model is tier {model.quality_tier}",
            f"p50 {st.p50_ms:.0f} ms over {st.samples} calls" if st.p50_ms else "no latency history yet",
            "unpriced" if cost is None else f"estimated ${cost:.5f}",
            f"success {reliability:.0%}" + ("" if st.samples >= 5 else " (prior)")]))
    out.sort(key=lambda s: (s.rejected is not None, -s.score))
    return out
