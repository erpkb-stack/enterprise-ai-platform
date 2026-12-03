from dataclasses import dataclass, field

from app.core.errors import PermissionDenied

PERMISSIONS: dict[str, str] = {
    "agents.read": "View agents and executions",
    "agents.write": "Create and edit agents",
    "agents.execute": "Run agents",
    "agents.publish": "Publish agents to environments",
    "workflows.read": "View workflows",
    "workflows.write": "Edit workflows",
    "workflows.execute": "Run workflows",
    "approvals.decide": "Approve or reject sensitive operations",
    "tools.read": "View tools",
    "tools.write": "Register and edit tools",
    "tools.execute": "Execute standard tools",
    "tools.execute.sensitive": "Execute tools with side effects",
    "ops.read": "Query operational telemetry",
    "mcp.manage": "Manage MCP servers",
    "models.read": "View models",
    "models.manage": "Manage providers, keys and models",
    "models.invoke": "Invoke models directly",
    "knowledge.read": "Search knowledge",
    "knowledge.write": "Ingest and delete documents",
    "knowledge.admin": "Manage who can read any document",
    "memory.read": "Read own and shared memory",
    "memory.write": "Write own memory",
    "memory.share": "Write shared organizational knowledge",
    "analytics.query": "Ask analytical questions",
    "analytics.sql": "Run hand-written read-only SQL",
    "analytics.sensitive": "Read columns marked sensitive",
    "analytics.manage": "Manage data sources",
    "evaluation.read": "View evaluations",
    "evaluation.run": "Run evaluations and edit datasets",
    "observability.read": "View traces and telemetry",
    "audit.read": "View the audit trail",
    "budgets.manage": "Set spending limits",
    "users.manage": "Manage users, roles and teams",
    "platform.manage": "Change platform settings and webhooks",
}

_READS = {p for p in PERMISSIONS if p.endswith(".read")} - {"audit.read", "ops.read"}
ROLE_TEMPLATES: dict[str, tuple[str, set[str]]] = {
    "Administrator": ("Full control of the organization", set(PERMISSIONS)),
    "Engineer": ("Builds agents, tools, workflows and evaluations",
                 set(PERMISSIONS) - {"users.manage", "platform.manage", "audit.read", "analytics.sensitive", "models.manage", "knowledge.admin",
                                     "budgets.manage"}),
    "Analyst": ("Asks questions of data and knowledge",
                _READS | {"agents.execute", "workflows.execute", "tools.execute", "analytics.query", "analytics.sql",
                          "memory.write", "knowledge.write"}),
    "Viewer": ("Read-only access", _READS),
}


@dataclass(frozen=True)
class Principal:
    user_id: str
    org_id: str
    email: str
    name: str = ""
    permissions: frozenset[str] = field(default_factory=frozenset)
    auth_method: str = "jwt"

    def has(self, code: str) -> bool:
        return code in self.permissions

    def require(self, *codes: str) -> None:
        missing = [c for c in codes if c not in self.permissions]
        if missing:
            raise PermissionDenied("You do not have permission to do this", {"missing": missing})
