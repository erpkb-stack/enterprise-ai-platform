"""Deterministic grounding checks: does each claim rest on the source it cites?"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from app.models.test_engine import stem, words

_NUM = re.compile(r"\d+(?:[.,]\d+)*%?")
_CITE = re.compile(r"\[(\d{1,2})\]")


def _stems(text: str) -> set[str]:
    return {stem(w) for w in words(text)}


def support(claim: str, source: str) -> float:
    """Share of the claim's content words found in the source. A number absent from the source halves the score."""
    c = _stems(_CITE.sub("", claim))
    if not c:
        return 1.0
    score = len(c & _stems(source)) / len(c)
    nums = {n.replace(",", "") for n in _NUM.findall(_CITE.sub("", claim))}
    if nums and not nums <= {n.replace(",", "") for n in _NUM.findall(source)}:
        score *= 0.5
    return score


@dataclass
class Grounding:
    claims: list[dict[str, Any]]
    grounded_rate: float
    citation_accuracy: float | None
    invalid_citations: list[int]


def split_claims(answer: str) -> list[str]:
    # keep a trailing citation marker with the sentence it follows
    text = re.sub(r"([.!?])\s*((?:\[\d{1,2}\]\s*)+)", r" \2\1 ", answer)
    out = []
    for part in re.split(r"(?<=[.!?])\s+|\n+", text):
        part = part.strip(" -*•\t")
        if len(words(part)) >= 4:
            out.append(part)
    return out


def check(answer: str, sources: list[str], threshold: float = 0.5) -> Grounding:
    claims: list[dict[str, Any]] = []
    cited_total = cited_ok = 0
    invalid: set[int] = set()
    for sent in split_claims(answer):
        cites = [int(n) for n in _CITE.findall(sent)]
        for n in cites:
            if not 1 <= n <= len(sources):
                invalid.add(n)
        valid = [n for n in cites if 1 <= n <= len(sources)]
        best = max((support(sent, s) for s in sources), default=0.0)
        cited = max((support(sent, sources[n - 1]) for n in valid), default=None)
        if cites:
            cited_total += 1
            cited_ok += int(cited is not None and cited >= threshold)
        claims.append({"text": sent, "citations": cites, "support": round(best, 3), "grounded": best >= threshold,
                       "citation_support": round(cited, 3) if cited is not None else None})
    return Grounding(claims, sum(c["grounded"] for c in claims) / len(claims) if claims else 0.0,
                     cited_ok / cited_total if cited_total else None, sorted(invalid))
