"""Document parsing with hostile-input limits: type sniffing, size caps, zip-bomb checks, no macro or script execution."""

from __future__ import annotations

import csv
import io
import json
import zipfile
from dataclasses import dataclass, field
from pathlib import PurePath
from typing import Any

from app.core.errors import PolicyViolation, ValidationFailed

MAX_TEXT = 2_000_000
MAX_UNZIPPED = 200_000_000


@dataclass
class Section:
    text: str
    heading: str = ""
    page: int | None = None


@dataclass
class Parsed:
    sections: list[Section]
    meta: dict[str, Any] = field(default_factory=dict)


ALLOWED = {".pdf", ".docx", ".csv", ".xlsx", ".json", ".txt", ".md", ".log", ".html", ".htm"}


def check_file(filename: str, data: bytes, max_bytes: int) -> str:
    ext = PurePath(filename).suffix.lower()
    if ext not in ALLOWED:
        raise ValidationFailed(f"Unsupported file type {ext or '(none)'}", {"allowed": sorted(ALLOWED)})
    if not data:
        raise ValidationFailed("The file is empty")
    if len(data) > max_bytes:
        raise ValidationFailed(f"The file exceeds {max_bytes // 1_048_576} MB")
    if ext == ".pdf" and not data.startswith(b"%PDF-"):
        raise PolicyViolation("Content does not match the .pdf extension")
    if ext in (".docx", ".xlsx"):
        if not data.startswith(b"PK\x03\x04"):
            raise PolicyViolation(f"Content does not match the {ext} extension")
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                infos = z.infolist()
                if len(infos) > 5000 or sum(i.file_size for i in infos) > MAX_UNZIPPED:
                    raise PolicyViolation("Archive expands beyond the safe limit")
                if any("vbaProject" in i.filename for i in infos):
                    raise PolicyViolation("Documents containing macros are not accepted")
        except zipfile.BadZipFile as exc:
            raise PolicyViolation("Corrupt archive") from exc
    if ext not in (".pdf", ".docx", ".xlsx") and b"\x00" in data[:8192]:
        raise PolicyViolation("Binary content in a text file")
    return ext


def _table(rows: list[list[str]], label: str) -> list[Section]:
    """Rows become self-describing lines so a chunk is meaningful without its header."""
    if not rows:
        return []
    head, body = rows[0], rows[1:]
    out = []
    for i in range(0, len(body), 20):
        lines = ["; ".join(f"{h}: {v}" for h, v in zip(head, r, strict=False) if v != "") for r in body[i:i + 20]]
        out.append(Section("\n".join(lines), f"{label} rows {i + 1}-{i + len(lines)}"))
    return out or [Section("; ".join(head), label)]


def _headed(lines: list[str]) -> list[Section]:
    sections: list[Section] = []
    heading, buf = "", []
    for line in lines:
        if line.startswith("#"):
            if any(b.strip() for b in buf):
                sections.append(Section("\n".join(buf).strip(), heading))
            heading, buf = line.lstrip("# ").strip(), []
        else:
            buf.append(line)
    if any(b.strip() for b in buf):
        sections.append(Section("\n".join(buf).strip(), heading))
    return sections


def parse_html(text: str) -> Parsed:
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(text, "html.parser")
    for tag in soup(["script", "style", "noscript", "template", "iframe", "object", "svg"]):
        tag.decompose()
    for tag in soup.select("[hidden],[aria-hidden=true]"):
        tag.decompose()
    title = soup.title.get_text(strip=True) if soup.title else ""
    lines = [("# " if el.name.startswith("h") else "") + el.get_text(" ", strip=True)
             for el in soup.find_all(["h1", "h2", "h3", "h4", "p", "li", "td", "pre"])]
    return Parsed(_headed(lines) or [Section(soup.get_text(" ", strip=True))], {"title": title} if title else {})


def parse(filename: str, data: bytes) -> Parsed:
    ext = PurePath(filename).suffix.lower()
    parsed = _parse(ext, data)
    parsed.sections = [s for s in parsed.sections if s.text.strip()]
    if not parsed.sections:
        raise ValidationFailed("No readable text was found in the document")
    total = 0
    for s in parsed.sections:
        total += len(s.text)
    if total > MAX_TEXT:
        raise PolicyViolation("Document text exceeds the safe limit")
    parsed.meta |= {"characters": total, "sections": len(parsed.sections), "extension": ext}
    return parsed


def _parse(ext: str, data: bytes) -> Parsed:
    if ext == ".pdf":
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise ValidationFailed("Encrypted PDFs are not supported")
        info = reader.metadata or {}
        meta = {"pages": len(reader.pages)} | {k: str(info.get(f"/{v}")) for k, v in
                                               (("title", "Title"), ("author", "Author")) if info.get(f"/{v}")}
        return Parsed([Section(p.extract_text() or "", "", i + 1) for i, p in enumerate(reader.pages[:2000])], meta)
    if ext == ".docx":
        import docx

        d = docx.Document(io.BytesIO(data))
        lines = [("# " if (p.style and p.style.name.startswith(("Heading", "Title"))) else "") + p.text
                 for p in d.paragraphs]
        sections = _headed(lines)
        for i, t in enumerate(d.tables):
            sections += _table([[c.text.strip() for c in r.cells] for r in t.rows], f"Table {i + 1}")
        cp = d.core_properties
        return Parsed(sections, {k: str(v) for k, v in (("author", cp.author), ("title", cp.title),
                                                       ("modified", cp.modified)) if v})
    if ext == ".xlsx":
        import openpyxl

        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        sections = []
        for ws in wb.worksheets:
            rows = [["" if c is None else str(c) for c in r] for r in ws.iter_rows(values_only=True, max_row=20000)]
            sections += _table([r for r in rows if any(r)], ws.title)
        return Parsed(sections, {"sheets": wb.sheetnames})
    text = data.decode("utf-8", errors="replace")
    if ext == ".csv":
        rows = list(csv.reader(io.StringIO(text)))[:20000]
        return Parsed(_table(rows, "CSV"), {"rows": max(0, len(rows) - 1), "columns": rows[0] if rows else []})
    if ext == ".json":
        try:
            value = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValidationFailed(f"Invalid JSON: {exc.msg}") from exc
        if isinstance(value, list):
            return Parsed([Section(json.dumps(v, ensure_ascii=False), f"Item {i + 1}") for i, v in enumerate(value[:5000])])
        if isinstance(value, dict):
            return Parsed([Section(json.dumps(v, ensure_ascii=False) if not isinstance(v, str) else v, str(k))
                           for k, v in value.items()])
        return Parsed([Section(str(value))])
    if ext in (".html", ".htm"):
        return parse_html(text)
    return Parsed(_headed(text.splitlines()) if ext == ".md" else [Section(text)])
