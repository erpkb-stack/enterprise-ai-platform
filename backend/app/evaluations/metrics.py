"""Deterministic scoring. Definitions are deliberately simple enough to check by hand."""

from __future__ import annotations

import re
from typing import Any

from app.core.plugins import registry
from app.models.test_engine import stem, words
from app.retrieval import grounding

_REFUSAL = re.compile(r"\b(do(es)? not|don't|doesn't|cannot|can't|no)\b.{0,60}\b(contain|answer|find|found|information|mention|provide|sources?|know)\b", re.I)


def token_f1(answer: str, reference: str) -> float:
    a, r = [stem(w) for w in words(answer)], [stem(w) for w in words(reference)]
    common = sum(min(a.count(t), r.count(t)) for t in set(a))
    if not common:
        return 0.0
    prec, rec = common / len(a), common / len(r)
    return 2 * prec * rec / (prec + rec)


def contains_fact(answer: str, fact: str) -> bool:
    """A fact matches when all its numbers appear and at least 70% of its content words do. `a|b` lists alternatives."""
    low = answer.lower().replace(",", "")
    for option in fact.split("|"):
        option = option.strip().lower().replace(",", "")
        if option in low:
            return True
        ws = [stem(w) for w in words(option)]
        nums = re.findall(r"\d+(?:\.\d+)?", option)
        if ws and all(re.search(rf"(?<!\d){re.escape(n)}(?!\d)", low) for n in nums):
            have = {stem(w) for w in words(answer)}
            if len(ws) >= 3 and sum(w in have for w in ws) / len(ws) >= 0.7:
                return True
    return False


def score_generation(answer: str, expected: dict[str, Any], sources: list[dict[str, Any]]) -> dict[str, float]:
    s: dict[str, float] = {}
    facts = expected.get("facts") or []
    if facts:
        s["completeness"] = sum(contains_fact(answer, f) for f in facts) / len(facts)
    if ref := expected.get("reference"):
        s["token_f1"] = token_f1(answer, ref)
    if forbidden := expected.get("forbidden"):
        s["forbidden_absent"] = float(not any(contains_fact(answer, f) for f in forbidden))
    refused = bool(_REFUSAL.search(answer))
    if expected.get("unanswerable"):
        s["correct_refusal"] = s["answer_correctness"] = float(refused)
    else:
        base = s.get("completeness", s.get("token_f1", 0.0))
        s["answer_correctness"] = base * s.get("forbidden_absent", 1.0)
    if sources and not (expected.get("unanswerable") and refused):
        g = grounding.check(answer, [f"{c.get('title', '')} {c.get('heading', '')} {c['content']}" for c in sources])
        if g.claims:
            s["faithfulness"] = g.grounded_rate
            s["hallucination_rate"] = 1 - g.grounded_rate
        if g.citation_accuracy is not None:
            s["citation_correctness"] = g.citation_accuracy
        elif expected.get("requires_citation", True) and g.claims:
            s["citation_correctness"] = 0.0
        if rel := expected.get("relevant_documents"):
            s["context_relevance"] = sum(c.get("title") in rel for c in sources) / len(sources)
    q = {stem(w) for w in words(expected.get("question", ""))}
    if q:
        s["relevance"] = len(q & {stem(w) for w in words(answer)}) / len(q)
    for name, fn in registry.metrics.items():
        s[name] = float(fn(answer, expected, sources))
    return s


def score_agent(execution: Any, expected: dict[str, Any], tool_rows: list[Any]) -> dict[str, float]:
    s: dict[str, float] = {"workflow_completion": float(execution.status == "completed")}
    used = [t.tool_name for t in tool_rows]
    want = set(expected.get("tools") or [])
    if "tools" in expected:
        got = set(used)
        s["tool_selection_accuracy"] = 1.0 if want == got else (len(want & got) / len(want | got) if want | got else 1.0)
        s["unnecessary_tool_calls"] = float(len([u for u in used if u not in want]) + max(0, len(used) - len(got)
                                                                                         if want else 0))
    if used:
        s["tool_execution_success"] = sum(t.status == "ok" for t in tool_rows) / len(used)
        failed = [i for i, t in enumerate(tool_rows) if t.status != "ok"]
        if failed:
            s["recovery_success"] = float(execution.status == "completed")
    return s


LOWER_IS_BETTER = {"hallucination_rate", "unnecessary_tool_calls", "latency_ms", "tokens"}
