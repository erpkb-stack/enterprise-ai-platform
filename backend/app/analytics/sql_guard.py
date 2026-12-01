"""Static SQL policy. Everything here runs on the parsed AST; nothing relies on string matching.

This is one of seven controls: AST policy, table allow-list, function allow-list, sensitive-column lineage, cost ceiling,
read-only transaction under a read-only role, and row/time limits.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import traverse_scope

from app.core.errors import PolicyViolation, ValidationFailed

_FORBIDDEN = tuple(
    getattr(exp, n) for n in (
        "Insert", "Update", "Delete", "Merge", "Drop", "Create", "Alter", "AlterColumn", "TruncateTable", "Command", "Copy",
        "Into", "Lock", "Set", "SetItem", "Transaction", "Commit", "Rollback", "Use", "Pragma", "Describe", "Kill", "LoadData",
        "Grant", "Revoke", "Attach", "Detach", "Analyze", "Export", "Show", "TableColumn", "ReadCSV", "Placeholder", "Parameter",
        "SessionParameter", "Introducer", "Cache", "Uncache", "Refresh", "Comment", "Lateral", "UDTF", "RowFormatSerdeProperty",
        "Execute", "Declare",
    ) if hasattr(exp, n)
)
# Functions sqlglot does not model must be named here. Deny by default keeps pg_read_file, dblink, pg_sleep, lo_import,
# load_extension, query_to_xml and whatever ships next out, without having to list them.
_ALLOWED_ANONYMOUS = {
    "to_char", "date_part", "percentile_cont", "percentile_disc", "mode", "regr_slope", "regr_intercept", "regr_r2", "corr",
    "age", "make_date", "width_bucket", "strftime", "julianday", "date", "datetime", "printf", "ifnull", "nullif", "trunc",
    "initcap", "split_part", "quarter", "week", "weekday", "dayname", "monthname", "last_day", "period_diff",
    "cume_dist", "percent_rank", "ntile", "justify_days",
}
_DENIED_CLASSES = {"CurrentVersion", "Version", "CurrentUser", "SessionUser", "CurrentSchema", "CurrentDatabase", "CurrentCatalog",
                   "CurrentRole", "JSONTable", "XMLTable", "ReadParquet", "Rand", "RowToJSON", "ToJson"}
_DENIED_TYPED = {"current_user", "session_user", "current_schema", "current_database", "version", "sleep", "load_file"}


@dataclass
class GuardPolicy:
    allowed_tables: set[str] = field(default_factory=set)
    sensitive_columns: set[str] = field(default_factory=set)  # "table.column"
    row_limit: int = 500
    max_joins: int = 8
    allow_sensitive: bool = False


@dataclass
class Guarded:
    sql: str
    tables: list[str]
    columns: list[str]
    checks: list[dict[str, Any]]


def _is_order_alias(col: exp.Column) -> bool:
    """`SELECT COUNT(*) AS customers ... ORDER BY customers`: a bare ORDER BY name binds to the output alias first."""
    order = col.parent.parent if isinstance(col.parent, exp.Ordered) else None
    select = order.parent if isinstance(order, exp.Order) else None
    return (not col.table and isinstance(select, exp.Select)
            and col.name.lower() in {e.alias.lower() for e in select.expressions if isinstance(e, exp.Alias)})


def validate_sql(sql: str, dialect: str, schema: dict[str, dict[str, str]], policy: GuardPolicy) -> Guarded:
    checks: list[dict[str, Any]] = []

    def passed(name: str, detail: str = "") -> None:
        checks.append({"check": name, "detail": detail})

    if len(sql) > 8000 or "\x00" in sql:
        raise PolicyViolation("Query is too long or malformed")
    try:
        statements = [s for s in sqlglot.parse(sql, read=dialect) if s is not None]
    except SqlglotError as exc:
        raise ValidationFailed(f"SQL syntax error: {str(exc).splitlines()[0][:200]}") from exc
    if len(statements) != 1:
        raise PolicyViolation("Exactly one statement is allowed")
    tree = statements[0]
    if not isinstance(tree, exp.Select | exp.SetOperation):
        raise PolicyViolation("Only SELECT queries are allowed", {"statement": type(tree).__name__})
    passed("single SELECT")
    for node in tree.walk():
        if isinstance(node, _FORBIDDEN):
            raise PolicyViolation(f"{type(node).__name__} is not allowed in analytical queries")
        if isinstance(node, exp.Anonymous) and node.name.lower() not in _ALLOWED_ANONYMOUS:
            raise PolicyViolation(f"Function {node.name.lower()} is not allowed")
        if isinstance(node, exp.Func) and not isinstance(node, exp.Anonymous) and (
                node.sql_name().lower() in _DENIED_TYPED or type(node).__name__ in _DENIED_CLASSES):
            raise PolicyViolation(f"Function {node.sql_name().lower()} is not allowed")
        if isinstance(node, exp.With) and node.args.get("recursive"):
            raise PolicyViolation("Recursive queries are not allowed")
        if isinstance(node, exp.Table) and not isinstance(node.this, exp.Identifier):
            raise PolicyViolation("Table functions are not allowed")
    passed("no write, session or unsafe function nodes")
    if len(list(tree.find_all(exp.Join))) > policy.max_joins:
        raise PolicyViolation(f"More than {policy.max_joins} joins")
    # Whole-row references (SELECT c FROM customers c, customers::text) would smuggle every column past a per-column
    # check. Any column spelled like a relation in scope is refused unless it is a genuine column name.
    relations = {t.alias_or_name.lower() for t in tree.find_all(exp.Table, exp.Subquery, exp.CTE)}
    relations |= {t.name.lower() for t in tree.find_all(exp.Table)}
    real_columns = {c.lower() for cols in schema.values() for c in cols}
    for col in tree.find_all(exp.Column):
        if _is_order_alias(col):
            continue
        if col.name.lower() in relations and col.name.lower() not in real_columns:
            raise PolicyViolation("Whole-row references are not allowed")
    if clash := relations & real_columns:
        raise PolicyViolation("A table alias may not reuse a column name", {"aliases": sorted(clash)})
    ctes = {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}
    tables: set[str] = set()
    for t in tree.find_all(exp.Table):
        name = t.name.lower()
        if (alias := t.args.get("alias")) and alias.args.get("columns"):
            # FROM customers AS t(a, b) renames columns and would hide which one is being read.
            raise PolicyViolation("Renaming columns in a table alias is not allowed")
        if t.db and t.db.lower() not in ("public", "main") or t.catalog:
            raise PolicyViolation(f"Schema {t.db or t.catalog} is not accessible")
        if name in ctes and not t.db:
            continue
        if name not in {x.lower() for x in policy.allowed_tables}:
            raise PolicyViolation(f"Table {name} is not available to this data source")
        tables.add(name)
    if not tables:
        raise PolicyViolation("The query must read from a permitted table")
    passed("tables permitted", ", ".join(sorted(tables)))
    for t in tree.find_all(exp.Table):  # one spelling, so qualification resolves against the cached schema
        t.set("db", None)
    try:
        qualified = qualify(tree.copy(), schema=schema, dialect=dialect, validate_qualify_columns=True, quote_identifiers=False,
                            identify=False)
    except SqlglotError as exc:
        raise ValidationFailed(f"Unknown or ambiguous column: {str(exc).splitlines()[0][:200]}") from exc
    for star in qualified.find_all(exp.Star):
        if not isinstance(star.parent, exp.Count):
            raise PolicyViolation("Wildcards could not be resolved to named columns")
    sensitive = {s.lower() for s in policy.sensitive_columns}
    used: set[str] = set()
    for scope in traverse_scope(qualified):
        for col in scope.columns:
            src = scope.sources.get(col.table)
            if src is None and scope.parent:
                src = scope.parent.sources.get(col.table)
            if isinstance(src, exp.Table):
                used.add(f"{src.name}.{col.name}".lower())
    # Anything the cached schema does not know (system columns such as ctid) is refused rather than trusted.
    known = {f"{t}.{c}".lower() for t, cols in schema.items() for c in cols}
    if unknown := sorted(used - known):
        raise PolicyViolation("The query reads unknown columns", {"columns": unknown})
    if hit := sorted(used & sensitive):
        if not policy.allow_sensitive:
            raise PolicyViolation("The query reads restricted columns", {"columns": hit})
        passed("restricted columns permitted for this user", ", ".join(hit))
    else:
        passed("no restricted columns")
    limit = qualified.args.get("limit")
    current = None
    if limit is not None:
        try:
            current = int(limit.expression.name)
        except (AttributeError, ValueError):
            current = None
    if current is None or current > policy.row_limit:
        qualified = qualified.limit(policy.row_limit, copy=False)
    passed("row limit", str(min(current or policy.row_limit, policy.row_limit)))
    # Execute the user-shaped query rather than the fully qualified rewrite, which keeps it readable in the UI.
    final = tree.copy()
    if current is None or current > policy.row_limit:
        final = final.limit(policy.row_limit, copy=False)
    return Guarded(final.sql(dialect=dialect, pretty=True), sorted(tables), sorted(used), checks)
