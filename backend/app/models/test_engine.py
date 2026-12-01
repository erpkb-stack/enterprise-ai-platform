"""Test engine: rule-based, NOT a language model.

It lets unit, security and end-to-end suites run quickly and reproducibly. It only runs when a request names it, it is
never a silent fallback, and everything it produces carries provider kind `test_engine`, which the UI labels.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import uuid
from collections.abc import AsyncIterator
from typing import Any

from app.models.base import ChatRequest, Delta, ToolCall

_WORD = re.compile(r"[a-z0-9]+")
_STOP = set("a an and are as at be by for from has have how in is it of on or that the this to was what when which with "
            "who why will our we you your do does did their them they its about into than then use using".split())


def words(text: str) -> list[str]:
    return [w for w in _WORD.findall(text.lower()) if w not in _STOP]


def stem(word: str) -> str:
    for suffix in ("ations", "ation", "ingly", "ing", "edly", "ies", "ed", "es", "ly", "s"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            return word[: -len(suffix)]
    return word


def hash_embed(text: str, dim: int = 768) -> list[float]:
    """Feature-hashed bag of stems and bigrams. Lexical similarity only."""
    vec = [0.0] * dim
    toks = [stem(w) for w in words(text)]
    for feat, weight in [(t, 1.0) for t in toks] + [(f"{a}_{b}", 0.5) for a, b in zip(toks, toks[1:], strict=False)]:
        h = int.from_bytes(hashlib.blake2b(feat.encode(), digest_size=8).digest())
        vec[h % dim] += weight if (h >> 63) & 1 else -weight
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


class TestEngineProvider:
    kind = "test_engine"
    __test__ = False

    def __init__(self, base_url: str = "", api_key: str | None = None):
        pass

    async def aclose(self) -> None:
        pass

    async def stream(self, req: ChatRequest) -> AsyncIterator[Delta]:
        user = next((m.content for m in reversed(req.messages) if m.role == "user"), "")
        system = " ".join(m.content for m in req.messages if m.role == "system")
        results = [m for m in req.messages if m.role == "tool"]
        n_in = sum(len(m.content) for m in req.messages) // 4
        if m := re.search(r"\[\[fail:(\w+)\]\]", user):
            from app.core.errors import ProviderError

            raise ProviderError("Injected failure", retryable=m.group(1) == "retryable")
        if req.response_schema:
            text = json.dumps(self._fill(req.response_schema, user))
        elif req.tools and not results:
            tool = max(req.tools, key=lambda t: self._overlap(user, f"{t.name} {t.description}"))
            yield Delta(tool_call=ToolCall("call_" + uuid.uuid4().hex[:8], tool.name, self._args(tool.input_schema, user)))
            yield Delta(input_tokens=n_in, output_tokens=12, finish_reason="tool_calls")
            return
        else:
            text = self._extract(user, system, results[-1].content if results else "")
        for piece in re.findall(r"\S+\s*", text):
            yield Delta(text=piece)
        yield Delta(input_tokens=n_in, output_tokens=max(1, len(text) // 4), finish_reason="stop")

    @staticmethod
    def _overlap(a: str, b: str) -> float:
        x, y = {stem(w) for w in words(a)}, {stem(w) for w in words(b.replace("_", " ").replace(".", " "))}
        return len(x & y) / (len(y) ** 0.5 or 1)

    @staticmethod
    def _args(schema: dict[str, Any], user: str) -> dict[str, Any]:
        args: dict[str, Any] = {}
        for name in schema.get("required", []):
            spec = schema.get("properties", {}).get(name, {})
            if "enum" in spec:
                args[name] = next((e for e in spec["enum"] if str(e).lower() in user.lower()), spec["enum"][0])
            elif spec.get("type") in ("integer", "number"):
                m = re.search(r"\d+", user)
                args[name] = int(m.group()) if m else 1
            elif spec.get("type") == "boolean":
                args[name] = True
            else:
                m = re.search(r"\b[A-Z]{2,}-\d+\b", user) or re.search(r"[\"“]([^\"”]+)[\"”]", user)
                args[name] = (m.group(1) if m and m.lastindex else m.group()) if m else user[:200]
        return args

    def _fill(self, schema: dict[str, Any], user: str) -> Any:
        kind = schema.get("type")
        if "enum" in schema:
            return schema["enum"][0]
        if kind == "object":
            return {k: self._fill(v, user) for k, v in schema.get("properties", {}).items()}
        if kind == "array":
            return [self._fill(schema.get("items", {"type": "string"}), user)]
        return {"integer": 1, "number": 0.5, "boolean": True}.get(kind or "", user[:120])

    def _extract(self, user: str, system: str, tool_result: str) -> str:
        """Extractive answer: rank source sentences by overlap with the question, keep their citation markers."""
        blocks = re.findall(r"\[(\d+)\][^\n]*\n<data[^>]*>\n(.*?)\n</data", user + "\n" + system, re.S)
        question = user.rsplit("Question:", 1)[-1]
        if blocks:
            scored = []
            for num, body in blocks:
                for sent in re.split(r"(?<=[.!?])\s+|\n+", body):
                    if len(sent) > 25:
                        scored.append((self._overlap(question, sent), f"{sent.strip()} [{num}]"))
            scored.sort(key=lambda p: -p[0])
            return " ".join(s for _, s in scored[:3]) or "The sources do not answer this."
        if tool_result:
            body = re.sub(r"</?data[^>]*>", "", tool_result).strip()
            return f"Result: {body[:600]}"
        return f"[test engine] {question.strip()[:200]}"

    async def embed(self, model: str, texts: list[str]) -> list[list[float]]:
        return [hash_embed(t) for t in texts]

    async def list_models(self) -> list[str]:
        return ["test-engine"]
