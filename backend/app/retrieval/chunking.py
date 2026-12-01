from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from app.retrieval.parsing import Section


@dataclass
class Chunk:
    content: str
    heading: str
    tokens: int
    meta: dict[str, Any]


def count_tokens(text: str) -> int:
    """Vendor-neutral estimate: words plus a share of punctuation tracks BPE within ~10% on English prose."""
    return max(1, round(len(re.findall(r"\w+", text)) * 1.25 + len(re.findall(r"[^\w\s]", text)) * 0.4))


def sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(\[])|\n{1,}", text) if s.strip()]


def _pack(units: list[str], size: int, overlap: int, sep: str) -> list[str]:
    out: list[str] = []
    buf: list[str] = []
    total = 0
    for u in units:
        n = count_tokens(u)
        if n > size:  # a single unit larger than the budget is split on words
            ws = u.split()
            step = max(1, int(size / 1.3))
            parts = [" ".join(ws[i:i + step]) for i in range(0, len(ws), step)]
            if buf:
                out.append(sep.join(buf))
                buf, total = [], 0
            out += parts[:-1]
            buf, total = [parts[-1]], count_tokens(parts[-1])
            continue
        if buf and total + n > size:
            out.append(sep.join(buf))
            tail: list[str] = []
            t = 0
            for prev in reversed(buf):
                p = count_tokens(prev)
                if t + p > overlap:
                    break
                tail.insert(0, prev)
                t += p
            buf, total = tail, t
        buf.append(u)
        total += n
    if buf:
        out.append(sep.join(buf))
    return out


def chunk_sections(sections: list[Section], strategy: str = "structure", size: int = 220, overlap: int = 40) -> list[Chunk]:
    """fixed: sliding token windows · sentence: whole sentences across sections · structure: never crosses a heading."""
    size, overlap = max(40, min(size, 1200)), max(0, min(overlap, size // 2))
    chunks: list[Chunk] = []

    def add(text: str, s: Section) -> None:
        if text.strip():
            chunks.append(Chunk(text.strip(), s.heading, count_tokens(text), {"page": s.page} if s.page else {}))

    if strategy == "structure":
        for s in sections:
            for text in _pack(sentences(s.text), size, overlap, "\n" if "; " in s.text and "\n" in s.text else " "):
                add(text, s)
    else:
        joined = Section("\n".join(s.text for s in sections), sections[0].heading if sections else "")
        units = joined.text.split() if strategy == "fixed" else sentences(joined.text)
        for text in _pack(units, size, overlap, " "):
            add(text, joined)
    return chunks
