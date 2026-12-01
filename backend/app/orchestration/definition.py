from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.core.errors import ValidationFailed

NODE_TYPES = {"input", "output", "agent", "supervisor", "planner", "tool", "retrieval", "sql", "condition", "approval",
              "transform", "aggregate"}
REQUIRED: dict[str, list[str]] = {"agent": ["agent"], "supervisor": ["agents"], "planner": ["agents"], "tool": ["tool"],
                                  "condition": ["left", "op"], "transform": ["template"]}


class NodeDef(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str = Field(pattern=r"^[a-z][a-z0-9_]{0,40}$")
    type: str
    label: str = ""
    config: dict[str, Any] = {}
    x: float = 0
    y: float = 0


class EdgeDef(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: str
    target: str
    branch: str | None = None


class WorkflowDef(BaseModel):
    nodes: list[NodeDef]
    edges: list[EdgeDef]


def validate_definition(d: WorkflowDef) -> list[str]:
    """Returns problems; empty means executable."""
    problems: list[str] = []
    keys = [n.key for n in d.nodes]
    by = {n.key: n for n in d.nodes}
    if len(set(keys)) != len(keys):
        problems.append("Node keys must be unique")
    if len(d.nodes) > 60:
        problems.append("A workflow may have at most 60 nodes")
    for n in d.nodes:
        if n.type not in NODE_TYPES:
            problems.append(f"{n.key}: unknown type {n.type}")
        for f in REQUIRED.get(n.type, []):
            if not n.config.get(f):
                problems.append(f"{n.key}: {f} is required")
    inputs = [n for n in d.nodes if n.type == "input"]
    if len(inputs) != 1:
        problems.append("Exactly one input node is required")
    if not any(n.type == "output" for n in d.nodes):
        problems.append("At least one output node is required")
    for e in d.edges:
        if e.source not in by or e.target not in by:
            problems.append(f"Edge {e.source} → {e.target} refers to a missing node")
    if problems:
        return problems
    out: dict[str, list[EdgeDef]] = {k: [] for k in keys}
    for e in d.edges:
        out[e.source].append(e)
    for n in d.nodes:
        branches = {e.branch for e in out[n.key]}
        if n.type == "condition" and not branches <= {"true", "false"}:
            problems.append(f"{n.key}: condition edges must be labelled true or false")
        if n.type == "condition" and not branches:
            problems.append(f"{n.key}: has no outgoing edge")
        if n.type == "output" and out[n.key]:
            problems.append(f"{n.key}: output nodes cannot have outgoing edges")
        if n.type not in ("output", "condition", "approval") and not out[n.key]:
            problems.append(f"{n.key}: is not connected to anything downstream")
    seen: set[str] = set()
    stack = [inputs[0].key]
    while stack:
        k = stack.pop()
        if k not in seen:
            seen.add(k)
            stack += [e.target for e in out[k]]
    problems += [f"{k}: cannot be reached from the input" for k in keys if k not in seen]
    state: dict[str, int] = {}

    def cyclic(k: str) -> bool:
        state[k] = 1
        for e in out[k]:
            if state.get(e.target) == 1 or (e.target not in state and cyclic(e.target)):
                return True
        state[k] = 2
        return False

    if cyclic(inputs[0].key):
        problems.append("The graph contains a cycle")
    return problems


def ensure_valid(d: WorkflowDef) -> None:
    if problems := validate_definition(d):
        raise ValidationFailed("The workflow is not valid", {"problems": problems})


def render(template: Any, scope: dict[str, Any]) -> Any:
    """{{path.to.value}} substitution. No expressions, so no code execution."""
    if isinstance(template, dict):
        return {k: render(v, scope) for k, v in template.items()}
    if isinstance(template, list):
        return [render(v, scope) for v in template]
    if not isinstance(template, str):
        return template

    def look(path: str) -> Any:
        cur: Any = scope
        for part in path.strip().split("."):
            if isinstance(cur, dict):
                cur = cur.get(part)
            elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
                cur = cur[int(part)]
            else:
                return None
        return cur

    whole = re.fullmatch(r"\{\{([^{}]+)\}\}", template.strip())
    if whole:
        return look(whole.group(1))
    return re.sub(r"\{\{([^{}]+)\}\}", lambda m: "" if (v := look(m.group(1))) is None else str(v), template)


def compare(left: Any, op: str, right: Any) -> bool:
    def num(v: Any) -> float:
        try:
            return float(v)
        except (TypeError, ValueError):
            return float("nan")

    match op:
        case "exists":
            return left not in (None, "", [], {})
        case "contains":
            return str(right).lower() in str(left).lower()
        case "not_contains":
            return str(right).lower() not in str(left).lower()
        case "equals":
            return str(left).strip().lower() == str(right).strip().lower()
        case "gt":
            return num(left) > num(right)
        case "lt":
            return num(left) < num(right)
        case "gte":
            return num(left) >= num(right)
        case "lte":
            return num(left) <= num(right)
    raise ValidationFailed(f"Unknown operator {op}")
