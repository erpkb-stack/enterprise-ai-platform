from __future__ import annotations

import asyncio
import math
from typing import Any, Protocol

from app.core.errors import ProviderUnconfigured
from app.core.plugins import registry
from app.models.test_engine import stem, words


class Reranker(Protocol):
    async def score(self, query: str, docs: list[str]) -> list[float]: ...


class LexicalReranker:
    """BM25 over the candidate set plus phrase and coverage bonuses. No model, sub-millisecond."""

    async def score(self, query: str, docs: list[str]) -> list[float]:
        q = [stem(w) for w in words(query)]
        toks = [[stem(w) for w in words(d)] for d in docs]
        avg = sum(map(len, toks)) / len(toks) if toks else 1
        out = []
        for t in toks:
            s = 0.0
            for term in set(q):
                df = sum(term in x for x in toks)
                tf = t.count(term)
                idf = math.log(1 + (len(toks) - df + 0.5) / (df + 0.5))
                s += idf * tf * 2.2 / (tf + 1.2 * (0.25 + 0.75 * len(t) / (avg or 1)))
            coverage = len(set(q) & set(t)) / (len(set(q)) or 1)
            bigrams = set(zip(q, q[1:], strict=False)) & set(zip(t, t[1:], strict=False))
            out.append(s + coverage + 0.5 * len(bigrams))
        top = max(out, default=0) or 1
        return [s / top for s in out]


class CrossEncoderReranker:
    """sentence-transformers cross-encoder. Optional dependency (requirements-ml.txt)."""

    def __init__(self, model: str = "cross-encoder/ms-marco-MiniLM-L-6-v2"):
        self.name, self._model = model, None

    async def score(self, query: str, docs: list[str]) -> list[float]:
        if self._model is None:
            try:
                from sentence_transformers import CrossEncoder
            except ImportError as exc:
                raise ProviderUnconfigured(
                    "Cross-encoder reranking needs requirements-ml.txt. Choose 'lexical' or install it.") from exc
            self._model = await asyncio.to_thread(CrossEncoder, self.name)
        raw: Any = await asyncio.to_thread(self._model.predict, [(query, d) for d in docs])
        return [1 / (1 + math.exp(-float(x))) for x in raw]


class NoReranker:
    async def score(self, query: str, docs: list[str]) -> list[float]:
        return [1 - i / (len(docs) or 1) for i in range(len(docs))]


_BUILTIN: dict[str, Reranker] = {"lexical": LexicalReranker(), "cross_encoder": CrossEncoderReranker(), "none": NoReranker()}


def get_reranker(name: str) -> Reranker:
    r = registry.rerankers.get(name) or _BUILTIN.get(name)
    if r is None:
        raise ProviderUnconfigured(f"Unknown reranker {name}")
    return r
