"""Intelligent task router.

Decides model, agent, tools, retrieval, approval and decomposition. It is feature-based and explainable: every decision
carries its reasons, costs no model call, and can be unit tested. Tool ranking blends keyword and embedding similarity when an
embedding model is reachable, and degrades to keywords when it is not.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

import numpy as np

from app.core.errors import AppError
from app.core.logging import get_logger
from app.models.test_engine import stem, words

log = get_logger(__name__)
_SENSITIVE = re.compile(r"\b(delete|remove|drop|send|post|publish|transfer|approve|grant|revoke|deploy|cancel|refund|update)\b", re.I)
_ANALYTIC = re.compile(r"\b(compare|investigate|analy[sz]e|why|root cause|trade-?offs?|evaluate|diagnose|forecast|explain|summari[sz]e)\b", re.I)
_LOOKUP = re.compile(r"\b(document|policy|decision|spec|runbook|design|according|handbook|guideline|standard|architecture|project)\w*\b", re.I)
_SMALLTALK = re.compile(r"^\s*(hi|hello|hey|thanks|thank you|good (morning|afternoon|evening)|ok|bye)\b[\s!.]*$", re.I)
_vec_cache: dict[str, list[float]] = {}


@dataclass
class RoutableTool:
    name: str
    description: str
    keywords: list[str]
    requires_approval: bool = False


@dataclass
class RoutingDecision:
    complexity: float
    tools: list[str] = field(default_factory=list)
    tool_scores: dict[str, float] = field(default_factory=dict)
    use_retrieval: bool = False
    needs_approval: bool = False
    decompose: bool = False
    subtasks: list[str] = field(default_factory=list)
    model: str | None = None
    agent: str | None = None
    agent_scores: dict[str, float] = field(default_factory=dict)
    reasons: list[str] = field(default_factory=list)
    confidence: float = 0.5

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def complexity(text: str) -> float:
    n = len(words(text))
    clauses = len(re.findall(r"\b(and|then|also|while|whereas|because)\b|[;?]", text, re.I))
    return round(min(1.0, 0.1 + n / 90 + 0.08 * clauses + 0.18 * len(set(m.lower() for m in _ANALYTIC.findall(text)))), 3)


def split_subtasks(text: str) -> list[str]:
    parts = re.split(r"\?\s+(?=[A-Z])|;\s+|\.\s+(?:then|next|finally|after that)[,\s]+|,?\s+(?:and then|then)\s+|,\s+and\s+(?=(?:identify|"
                     r"summari[sz]e|recommend|explain|find|list|draft|create)\b)", text, flags=re.I)
    return [p.strip(" ,.") for p in parts if len(words(p)) >= 2]


def _lex(query: str, name: str, description: str, keywords: list[str]) -> float:
    q = {stem(w) for w in words(query)}
    kw = {stem(w) for k in keywords for w in words(k.replace("_", " "))}
    nm = {stem(w) for w in words(name.replace("_", " "))}
    ds = {stem(w) for w in words(description)}
    if not q:
        return 0.0
    return min(1.0, (1.0 * len(q & nm) + 0.8 * len(q & kw) + 0.35 * len(q & ds)) / (2.2 + 0.12 * len(q)))


async def _semantic(org: str, query: str, texts: dict[str, str]) -> dict[str, float]:
    from app.models.gateway import gateway

    try:
        missing = [t for t in texts.values() if t not in _vec_cache]
        for t, v in zip(missing, await gateway.embed(org, missing), strict=True):
            _vec_cache[t] = v
        qv = np.array((await gateway.embed(org, [query]))[0])
        return {k: float(qv @ np.array(_vec_cache[t]) / ((np.linalg.norm(qv) * np.linalg.norm(_vec_cache[t])) or 1))
                for k, t in texts.items()}
    except AppError as exc:
        log.info("router semantic scoring unavailable", extra={"ctx": {"code": exc.code}})
        return {}


async def score(org: str, query: str, items: list[tuple[str, str, list[str]]], semantic: bool = True) -> dict[str, float]:
    lex = {n: _lex(query, n, d, k) for n, d, k in items}
    sem = await _semantic(org, query, {n: f"{n.replace('_', ' ')}: {d[:300]}" for n, d, _ in items}) if semantic and items else {}
    if not sem:
        return lex
    lo, hi = min(sem.values()), max(sem.values())
    spread = hi - lo or 1
    # Cosine values from small models cluster tightly; rank position within the set is the usable signal.
    return {n: round(0.65 * lex[n] + 0.35 * ((sem[n] - lo) / spread) * min(1.0, hi / 0.6), 4) for n in lex}


async def decide(org: str, query: str, tools: list[RoutableTool], *, retrieval_mode: str = "auto", has_knowledge: bool = False,
                 max_tools: int = 3, threshold: float = 0.22, semantic: bool = True) -> RoutingDecision:
    d = RoutingDecision(complexity=complexity(query))
    if _SMALLTALK.match(query):
        d.reasons.append("conversational input: no tools or retrieval")
        d.confidence = 0.95
        return d
    d.tool_scores = await score(org, query, [(t.name, t.description, t.keywords) for t in tools], semantic)
    ranked = sorted(d.tool_scores.items(), key=lambda kv: -kv[1])
    # A tool that changes data is offered only when the request asks for a change, however well its description matches.
    gated = {t.name for t in tools if t.requires_approval}
    if gated and not _SENSITIVE.search(query):
        dropped = [n for n, s in ranked if n in gated and s >= threshold]
        ranked = [(n, s) for n, s in ranked if n not in gated]
        if dropped:
            d.reasons.append(f"withheld {', '.join(dropped)}: the request does not ask for a change")
    if ranked and ranked[0][1] >= threshold:
        best = ranked[0][1]
        d.tools = [n for n, s in ranked if s >= max(threshold, 0.6 * best)][:max_tools]
        d.reasons.append("tools: " + ", ".join(f"{n} {d.tool_scores[n]:.2f}" for n in d.tools))
        gap = best - (ranked[1][1] if len(ranked) > 1 else 0)
        d.confidence = round(min(0.95, 0.5 + best / 2 + gap / 2), 2)
    elif tools:
        d.reasons.append(f"no tool scored above {threshold}")
    if has_knowledge and retrieval_mode != "never":
        wants = bool(_LOOKUP.search(query)) or not d.tools
        d.use_retrieval = retrieval_mode == "always" or wants
        d.reasons.append(f"retrieval {'on' if d.use_retrieval else 'off'} ({retrieval_mode})")
    chosen = [t for t in tools if t.name in d.tools]
    d.needs_approval = any(t.requires_approval for t in chosen)
    if d.needs_approval:
        d.reasons.append("a selected tool requires human approval")
    elif m := _SENSITIVE.search(query):
        d.reasons.append(f"'{m.group().lower()}' suggests a side effect; tools that change data will still ask for approval")
    d.subtasks = split_subtasks(query)
    d.decompose = len(d.subtasks) > 1 and d.complexity >= 0.35 or d.complexity >= 0.75
    if d.decompose:
        d.reasons.append(f"decompose: complexity {d.complexity:.2f}, {len(d.subtasks)} parts")
    return d


async def choose_agent(org: str, query: str, agents: list[dict[str, Any]], semantic: bool = True) -> RoutingDecision:
    d = RoutingDecision(complexity=complexity(query))
    d.agent_scores = await score(org, query, [(a["slug"], f"{a['name']}. {a['description']}", a.get("keywords", [])) for a in agents],
                                 semantic)
    ranked = sorted(d.agent_scores.items(), key=lambda kv: -kv[1])
    if ranked and ranked[0][1] > 0.12:
        d.agent = ranked[0][0]
        d.confidence = round(min(0.95, 0.4 + ranked[0][1] / 2 + (ranked[0][1] - (ranked[1][1] if len(ranked) > 1 else 0))), 2)
        d.reasons.append(f"{d.agent} scored {ranked[0][1]:.2f}" + (f", next {ranked[1][0]} {ranked[1][1]:.2f}" if len(ranked) > 1 else ""))
    else:
        d.reasons.append("no agent is a clear match")
        d.confidence = 0.2
    d.subtasks = split_subtasks(query)
    d.decompose = len(d.subtasks) > 1 and d.complexity >= 0.35
    return d
