"""A real MCP server (official SDK, Streamable HTTP, bearer auth) standing in for a project management system.

State lives in SQLite so writes persist. Run: python -m mcp_servers.projects_server
"""

import hmac
import json
import os
import sqlite3
from pathlib import Path
from typing import Any

import uvicorn
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import BaseModel
from starlette.responses import JSONResponse

DB = Path(os.environ.get("MCP_DB", Path(__file__).resolve().parents[1] / "var" / "projects.db"))
TOKEN = os.environ.get("MCP_DEMO_TOKEN", "")
HOSTS = os.environ.get("MCP_ALLOWED_HOSTS", "localhost:*,127.0.0.1:*").split(",")

SEED = [
    ("ATLAS-1", "Atlas checkout rewrite", "at_risk", 62, "Dana Whitfield", "Payment tokenization certification slipped 9 days",
     [("Ledger cutover", "done"), ("Tokenization certification", "blocked"), ("Regional rollout", "planned")]),
    ("BEACON-2", "Beacon data platform", "on_track", 78, "Idris Cole", "None",
     [("CDC pipelines", "done"), ("Semantic layer", "in_progress"), ("Access reviews", "planned")]),
    ("CEDAR-3", "Cedar identity consolidation", "off_track", 35, "Mei Tanaka", "Legacy directory export blocked by vendor contract",
     [("Directory audit", "done"), ("SSO migration", "in_progress"), ("Decommission legacy IdP", "planned")]),
    ("DELTA-4", "Delta search relevance", "complete", 100, "Priya Raman", "None",
     [("Hybrid retrieval", "done"), ("Reranking", "done")]),
]


def db() -> sqlite3.Connection:
    DB.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    conn.executescript("""
      CREATE TABLE IF NOT EXISTS projects(key TEXT PRIMARY KEY, name TEXT, status TEXT, progress INT, owner TEXT, blocker TEXT);
      CREATE TABLE IF NOT EXISTS milestones(project TEXT, name TEXT, status TEXT);
      CREATE TABLE IF NOT EXISTS updates(id INTEGER PRIMARY KEY, project TEXT, body TEXT, at TEXT DEFAULT CURRENT_TIMESTAMP);""")
    if not conn.execute("SELECT 1 FROM projects").fetchone():
        for key, name, status, prog, owner, blocker, ms in SEED:
            conn.execute("INSERT INTO projects VALUES (?,?,?,?,?,?)", (key, name, status, prog, owner, blocker))
            conn.executemany("INSERT INTO milestones VALUES (?,?,?)", [(key, n, s) for n, s in ms])
        conn.commit()
    return conn


class ProjectStatus(BaseModel):
    key: str
    name: str
    status: str
    progress_percent: int
    owner: str
    blocker: str
    milestones: list[dict[str, str]]
    updates: list[dict[str, str]]


mcp = FastMCP("project-management", stateless_http=True, json_response=True,
              transport_security=TransportSecuritySettings(allowed_hosts=HOSTS, allowed_origins=[]))


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
def list_projects(status: str = "") -> list[dict[str, Any]]:
    """List projects with status and progress. Optional status filter: on_track, at_risk, off_track, complete."""
    with db() as c:
        rows = c.execute("SELECT key,name,status,progress,owner FROM projects WHERE ?='' OR status=? ORDER BY key",
                         (status, status)).fetchall()
    return [dict(r) for r in rows]


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
def get_project_status(project: str) -> ProjectStatus:
    """Get the latest status of one project by key or name, including milestones, blocker and updates."""
    with db() as c:
        like = f"%{project.strip().split('-')[0]}%"
        r = c.execute("SELECT * FROM projects WHERE upper(key)=upper(?) OR name LIKE ? ORDER BY key LIMIT 1",
                      (project.strip(), like)).fetchone()
        if not r:
            raise ValueError(f"No project matches {project!r}")
        ms = [dict(m) for m in c.execute("SELECT name,status FROM milestones WHERE project=?", (r["key"],))]
        ups = [dict(u) for u in c.execute("SELECT body,at FROM updates WHERE project=? ORDER BY id DESC LIMIT 5", (r["key"],))]
    return ProjectStatus(key=r["key"], name=r["name"], status=r["status"], progress_percent=r["progress"], owner=r["owner"],
                         blocker=r["blocker"], milestones=ms, updates=ups)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False))
def post_project_update(project_key: str, body: str) -> dict[str, Any]:
    """Post a status update to a project. Changes the project record."""
    with db() as c:
        if not c.execute("SELECT 1 FROM projects WHERE key=?", (project_key,)).fetchone():
            raise ValueError(f"No project {project_key}")
        cur = c.execute("INSERT INTO updates(project, body) VALUES (?,?)", (project_key, body[:2000]))
        return {"update_id": cur.lastrowid, "project": project_key}


@mcp.resource("projects://portfolio")
def portfolio() -> str:
    """Portfolio summary"""
    with db() as c:
        return json.dumps([dict(r) for r in c.execute("SELECT * FROM projects")])


@mcp.prompt()
def weekly_summary(project: str) -> str:
    """Draft a weekly status summary"""
    return f"Summarize progress, blockers and next milestones for {project} in five sentences."


class BearerAuth:
    def __init__(self, app: Any):
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "http":
            auth = dict(scope["headers"]).get(b"authorization", b"").decode()
            if not TOKEN or not hmac.compare_digest(auth, f"Bearer {TOKEN}"):
                await JSONResponse({"error": "unauthorized"}, 401)(scope, receive, send)
                return
        await self.app(scope, receive, send)


app = BearerAuth(mcp.streamable_http_app())

if __name__ == "__main__":
    if not TOKEN:
        from app.core.config import get_settings  # local development reads the shared .env

        TOKEN = get_settings().mcp_demo_token
    uvicorn.run(app, host=os.environ.get("MCP_HOST", "127.0.0.1"), port=int(os.environ.get("MCP_PORT", "8412")),
                log_level="warning")
