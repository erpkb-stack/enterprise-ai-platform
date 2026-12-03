"""Time and arithmetic rules that small models get wrong, applied without the model.

A named period ("2025", "Q3 2025", "March 2026", "the first half of 2026") is turned into an exact date range and put in
the prompt. A generated query is then checked against what the question said about time: a named period must not become a
range relative to today, and a question that names no period must not get a date filter copied from an example.
Integer division is rewritten so that a ratio of counts keeps its fraction.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta

import sqlglot
from sqlglot import exp

from app.core.errors import ValidationFailed

_YEAR = r"((?:19|20)\d\d)"
_MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
           "november", "december"]
_ORDINAL = {"first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3, "fourth": 4, "4th": 4}
_MONTH_NAME = "|".join(["sept"] + [m[:3] + (m[3:] and f"(?:{m[3:]})?") for m in _MONTHS])
_MONTH = r"\b(" + _MONTH_NAME + r")\.?\s+(?:of\s+)?" + _YEAR + r"\b"

# Words that tie a question to today. When present, CURRENT_DATE is legitimate even next to a named year.
_RELATIVE = re.compile(
    r"\b(today|yesterday|now|recent(ly)?|ago|since|so far|to date|ytd|mtd|qtd|last|previous|prior|past|"
    r"(this|current|next)\s+(year|quarter|month|week|day)|(complete|completed|full|finished)\s+(years?|quarters?|months?|weeks?))\b",
    re.I)
# Any mention of time at all. Without one, a date filter in the query came from somewhere other than the question.
_TIME = re.compile(
    r"\b(years?|quarters?|months?|weeks?|days?|daily|weekly|monthly|quarterly|annual(ly)?|yearly|dates?|periods?|"
    r"seasons?|halfs?|halves|h[12]|q[1-4]|trends?|over time|when|during|before|after|between|until|through|"
    + _MONTH_NAME + r")\b|" + _YEAR, re.I)
_DATE_LITERAL = re.compile(r"^\d{4}-\d{2}(-\d{2})?")


@dataclass(frozen=True)
class Period:
    phrase: str
    start: date
    end: date  # exclusive

    def condition(self) -> str:
        return f"date_column >= DATE '{self.start.isoformat()}' AND date_column < DATE '{self.end.isoformat()}'"

    def hint(self) -> str:
        return f"'{self.phrase}' means {self.condition()}"

    def years(self) -> range:
        return range(self.start.year, (self.end - timedelta(days=1)).year + 1)


def _month_start(year: int, month: int) -> date:
    return date(year + (month - 1) // 12, (month - 1) % 12 + 1, 1)


def periods(question: str) -> list[Period]:
    """Named calendar periods in the question, most specific first; a year inside a longer phrase is not repeated."""
    found: list[tuple[int, int, Period]] = []

    def add(m: re.Match[str], start: date, end: date) -> None:
        if not any(a <= m.start() < b for a, b, _ in found):
            found.append((m.start(), m.end(), Period(m.group(0).strip(), start, end)))

    for m in re.finditer(rf"\b(?:q([1-4])|(first|second|third|fourth|1st|2nd|3rd|4th)\s+quarter)\s*(?:of\s+|,\s*)?{_YEAR}\b",
                         question, re.I):
        q, y = int(m.group(1) or _ORDINAL[m.group(2).lower()]), int(m.group(3))
        add(m, _month_start(y, 3 * q - 2), _month_start(y, 3 * q + 1))
    for m in re.finditer(rf"\b(?:(first|second|1st|2nd)\s+half|h([12]))\s*(?:of\s+|,\s*)?{_YEAR}\b", question, re.I):
        h, y = (_ORDINAL[m.group(1).lower()] if m.group(1) else int(m.group(2))), int(m.group(3))
        add(m, _month_start(y, 6 * h - 5), _month_start(y, 6 * h + 1))
    for m in re.finditer(_MONTH, question, re.I):
        mo = next(i for i, name in enumerate(_MONTHS, 1) if name.startswith(m.group(1).lower()[:3]))
        y = int(m.group(2))
        add(m, _month_start(y, mo), _month_start(y, mo + 1))
    for m in re.finditer(rf"\b(?:between\s+|from\s+)?{_YEAR}\s*(?:-|–|to|through|and)\s*{_YEAR}\b", question, re.I):
        a, b = sorted((int(m.group(1)), int(m.group(2))))
        add(m, date(a, 1, 1), date(b + 1, 1, 1))
    for m in re.finditer(rf"\b{_YEAR}\b", question):
        y = int(m.group(1))
        add(m, date(y, 1, 1), date(y + 1, 1, 1))
    return [p for _, _, p in sorted(found, key=lambda f: f[0])]


def is_relative(question: str) -> bool:
    return bool(_RELATIVE.search(question))


def mentions_time(question: str) -> bool:
    return bool(_TIME.search(question)) or is_relative(question)


def time_guidance(question: str) -> str:
    """Lines for the prompt that settle what the question means by time."""
    named = periods(question)
    if named:
        lines = [p.hint() for p in named]
        if not is_relative(question):
            lines.append("These are fixed calendar dates: write them as DATE literals, not relative to CURRENT_DATE.")
        return "\n".join(lines)
    if not mentions_time(question):
        return "The question names no time period: do not filter by date."
    return ""


def _relative_nodes(tree: exp.Expression) -> list[exp.Expression]:
    return list(tree.find_all(exp.CurrentDate, exp.CurrentTimestamp, exp.CurrentTime, exp.CurrentDatetime)) + [
        f for f in tree.find_all(exp.Anonymous) if f.name.lower() in {"now", "today", "getdate", "sysdate"}]


def _date_literals(tree: exp.Expression) -> list[str]:
    return [lit.this for lit in tree.find_all(exp.Literal) if lit.is_string and _DATE_LITERAL.match(lit.this)]


def check_periods(question: str, sql: str, dialect: str) -> None:
    """Refuse a query whose dates contradict the question; the message is the repair instruction."""
    try:
        tree = sqlglot.parse_one(sql, read=dialect)
    except sqlglot.errors.SqlglotError:
        return  # the guard reports syntax
    named, relative = periods(question), is_relative(question)
    if named:
        text = sql.lower()
        for p in named:
            if not any(str(y) in text for y in p.years()):
                raise ValidationFailed(f"The question asks about {p.phrase}, but the query never mentions it. "
                                       f"Filter with {p.condition()}")
        if not relative and _relative_nodes(tree):
            p = named[0]
            raise ValidationFailed(f"The question names {p.phrase}, a fixed period: do not use CURRENT_DATE. "
                                   f"Filter with {p.condition()}")
    elif not mentions_time(question) and (_relative_nodes(tree) or _date_literals(tree)):
        raise ValidationFailed("The question names no time period: remove the date filter and cover all dates")


_REAL = {"sqlite": "REAL"}
_NO_INTEGER_DIVISION = {"mysql", "bigquery", "snowflake", "oracle"}


def exact_division(sql: str, dialect: str) -> str:
    """COUNT(*) / COUNT(...) is integer division in PostgreSQL and SQLite: 79 / 4 = 19. Make the dividend non-integer."""
    if dialect in _NO_INTEGER_DIVISION:
        return sql
    try:
        tree = sqlglot.parse_one(sql, read=dialect)
    except sqlglot.errors.SqlglotError:
        return sql
    if not isinstance(tree, exp.Expression):
        return sql
    target = exp.DataType.build(_REAL.get(dialect, "NUMERIC"), dialect=dialect)
    changed = False
    for div in list(tree.find_all(exp.Div)):
        left = div.left
        if isinstance(left, exp.Cast) or (isinstance(left, exp.Literal) and not left.is_string and "." in left.this):
            continue
        if left.find(exp.Interval, exp.CurrentDate, exp.CurrentTimestamp) or (isinstance(left, exp.Literal) and left.is_string):
            continue
        div.set("this", exp.Cast(this=left.copy(), to=target.copy()))
        changed = True
    return tree.sql(dialect=dialect) if changed else sql


_TIME_PHRASE = re.compile(
    r"\s*,?\s*\b(?:(?:for|in|over|during|across|from|of|since)\s+)?(?:the\s+)?(?:last|previous|past|prior|this|current)\s+"
    r"(?:\w+\s+)?(?:years?|quarters?|months?|weeks?|days?)\b|\s*\b(?:today|yesterday|recently|so far|to date|ytd)\b|"
    r"\s*,?\s*\b(?:(?:for|in|during|of)\s+)?(?:the\s+)?(?:(?:first|second|third|fourth|1st|2nd|3rd|4th)\s+(?:quarter|half)\s+(?:of\s+)?"
    r"|q[1-4]\s+|h[12]\s+|(?:" + _MONTH_NAME + r")\.?\s+)?" + _YEAR + r"\b",
    re.I,
)


def _dated(node: exp.Expression) -> bool:
    return bool(_relative_nodes(node) or node.find(exp.Interval) or _date_literals(node)
                or any(isinstance(lit, exp.Literal) and not lit.is_string and re.fullmatch(r"(19|20)\d\d", lit.this)
                       for lit in node.find_all(exp.Literal)))


def without_time(question: str, sql: str, dialect: str) -> tuple[str, str] | None:
    """The same worked example with its period taken out of both the question and the WHERE clause, so a model can copy
    its joins and formulas without copying a date filter the new question never asked for. None if that is not clean."""
    try:
        tree = sqlglot.parse_one(sql, read=dialect)
    except sqlglot.errors.SqlglotError:
        return None
    where = tree.args.get("where")
    if where is not None:
        keep = [c for c in where.this.flatten() if not _dated(c)] if isinstance(where.this, exp.And) else (
            [] if _dated(where.this) else [where.this])
        tree.set("where", exp.Where(this=exp.and_(*keep)) if keep else None)
    if _relative_nodes(tree) or tree.find(exp.Interval) or _date_literals(tree):
        return None
    text = re.sub(r"\s+([?.!])", r"\1", _TIME_PHRASE.sub("", question)).strip()
    if mentions_time(text) or len(text.split()) < 3:  # still about time ("per month"): it would teach a breakdown
        return None
    return text, tree.sql(dialect=dialect)
