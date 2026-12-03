from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Computed,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

EMBED_DIM = 768


class Base(DeclarativeBase):
    __mapper_args__ = {"eager_defaults": True}
    type_annotation_map = {dict[str, Any]: JSONB, list[Any]: JSONB, datetime: DateTime(timezone=True)}


def uid() -> str:
    return str(uuid.uuid4())


class IdMixin:
    id: Mapped[str] = mapped_column(UUID(as_uuid=False), primary_key=True, default=uid)
    created_at: Mapped[datetime] = mapped_column(server_default=func.clock_timestamp())


class OrgMixin(IdMixin):
    organization_id: Mapped[str] = mapped_column(UUID(as_uuid=False), ForeignKey("organizations.id", ondelete="CASCADE"), index=True)


def fk(target: str, ondelete: str = "CASCADE", **kw: Any) -> Any:
    return mapped_column(ForeignKey(target, ondelete=ondelete), index=True, **kw)


def j(default: type = dict) -> Any:
    return mapped_column(JSONB, default=default, server_default=text("'{}'" if default is dict else "'[]'"), nullable=False)


# --- identity ---------------------------------------------------------------------------------------------
class Organization(IdMixin, Base):
    __tablename__ = "organizations"
    name: Mapped[str]
    slug: Mapped[str] = mapped_column(unique=True)
    settings: Mapped[dict[str, Any]] = j()


class Team(OrgMixin, Base):
    __tablename__ = "teams"
    __table_args__ = (UniqueConstraint("organization_id", "name"),)
    name: Mapped[str]
    description: Mapped[str] = mapped_column(default="")


class User(OrgMixin, Base):
    __tablename__ = "users"
    email: Mapped[str] = mapped_column(unique=True)
    name: Mapped[str]
    password_hash: Mapped[str | None]
    oidc_subject: Mapped[str | None] = mapped_column(unique=True)
    is_active: Mapped[bool] = mapped_column(default=True)
    failed_logins: Mapped[int] = mapped_column(default=0)
    locked_until: Mapped[datetime | None]
    last_login_at: Mapped[datetime | None]


class TeamMember(OrgMixin, Base):
    __tablename__ = "team_members"
    __table_args__ = (UniqueConstraint("team_id", "user_id"),)
    team_id: Mapped[str] = fk("teams.id")
    user_id: Mapped[str] = fk("users.id")


class Role(OrgMixin, Base):
    __tablename__ = "roles"
    __table_args__ = (UniqueConstraint("organization_id", "name"),)
    name: Mapped[str]
    description: Mapped[str] = mapped_column(default="")
    is_system: Mapped[bool] = mapped_column(default=False)


class Permission(Base):
    __tablename__ = "permissions"
    code: Mapped[str] = mapped_column(primary_key=True)
    description: Mapped[str]


class RolePermission(OrgMixin, Base):
    __tablename__ = "role_permissions"
    __table_args__ = (UniqueConstraint("role_id", "permission_code"),)
    role_id: Mapped[str] = fk("roles.id")
    permission_code: Mapped[str] = fk("permissions.code")


class UserRole(OrgMixin, Base):
    __tablename__ = "user_roles"
    __table_args__ = (UniqueConstraint("user_id", "role_id"),)
    user_id: Mapped[str] = fk("users.id")
    role_id: Mapped[str] = fk("roles.id")


class ApiKey(OrgMixin, Base):
    __tablename__ = "api_keys"
    user_id: Mapped[str] = fk("users.id")
    name: Mapped[str]
    prefix: Mapped[str]
    key_hash: Mapped[str] = mapped_column(unique=True)
    scopes: Mapped[list[Any]] = j(list)
    expires_at: Mapped[datetime | None]
    last_used_at: Mapped[datetime | None]
    revoked_at: Mapped[datetime | None]


class RefreshToken(OrgMixin, Base):
    __tablename__ = "refresh_tokens"
    user_id: Mapped[str] = fk("users.id")
    family_id: Mapped[str] = mapped_column(index=True)
    token_hash: Mapped[str] = mapped_column(unique=True)
    expires_at: Mapped[datetime]
    used_at: Mapped[datetime | None]
    revoked_at: Mapped[datetime | None]
    auth_level: Mapped[str] = mapped_column(default="password", server_default="password")  # password | mfa | sso


class UserMfa(OrgMixin, Base):
    """Kept apart from users so that no listing of users can ever carry it."""

    __tablename__ = "user_mfa"
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), unique=True)
    secret_ciphertext: Mapped[str] = mapped_column(Text)
    enabled_at: Mapped[datetime | None]
    last_step: Mapped[int] = mapped_column(BigInteger, default=0)  # a code works once
    failures: Mapped[int] = mapped_column(default=0)
    locked_until: Mapped[datetime | None]


class MfaRecoveryCode(OrgMixin, Base):
    __tablename__ = "mfa_recovery_codes"
    user_id: Mapped[str] = fk("users.id")
    code_hash: Mapped[str] = mapped_column(unique=True)
    used_at: Mapped[datetime | None]


class AuthToken(OrgMixin, Base):
    """Single-use links and challenges. Only the hash is stored."""

    __tablename__ = "auth_tokens"
    purpose: Mapped[str]  # invite | password_reset | mfa_challenge | mfa_enroll
    token_hash: Mapped[str] = mapped_column(unique=True)
    user_id: Mapped[str | None] = fk("users.id")
    email: Mapped[str] = mapped_column(default="")
    data: Mapped[dict[str, Any]] = j()
    created_by: Mapped[str | None] = mapped_column(UUID(as_uuid=False))
    expires_at: Mapped[datetime]
    used_at: Mapped[datetime | None]


class EmailMessage(OrgMixin, Base):
    __tablename__ = "email_messages"
    to_address: Mapped[str]
    kind: Mapped[str]
    subject: Mapped[str]
    body_ciphertext: Mapped[str | None] = mapped_column(Text)  # links are secrets; erased once sent
    status: Mapped[str] = mapped_column(default="queued")  # queued | sent | failed
    error: Mapped[str | None] = mapped_column(Text)
    sent_at: Mapped[datetime | None]


class AccessGrant(OrgMixin, Base):
    __tablename__ = "access_grants"
    __table_args__ = (
        UniqueConstraint("resource_type", "resource_id", "subject_type", "subject_id"),
        Index("ix_access_grants_resource", "resource_id"),
    )
    resource_type: Mapped[str]  # knowledge_base | document
    resource_id: Mapped[str] = mapped_column(UUID(as_uuid=False))
    subject_type: Mapped[str]  # user | team | role
    subject_id: Mapped[str] = mapped_column(UUID(as_uuid=False))
    granted_by: Mapped[str | None] = mapped_column(UUID(as_uuid=False))


class RestrictedTrace(OrgMixin, Base):
    """Work that touched a restricted document. Its details are shown only to the person it ran for."""

    __tablename__ = "restricted_traces"
    __table_args__ = (UniqueConstraint("organization_id", "trace_id"),)
    trace_id: Mapped[str]
    user_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False))


class Secret(OrgMixin, Base):
    __tablename__ = "secrets"
    __table_args__ = (UniqueConstraint("organization_id", "name"),)
    name: Mapped[str]
    ciphertext: Mapped[str] = mapped_column(Text)


# --- models -----------------------------------------------------------------------------------------------
class ModelProvider(OrgMixin, Base):
    __tablename__ = "model_providers"
    __table_args__ = (UniqueConstraint("organization_id", "name"),)
    name: Mapped[str]
    kind: Mapped[str]
    base_url: Mapped[str] = mapped_column(default="")
    secret_name: Mapped[str | None]
    env_key: Mapped[str | None]
    enabled: Mapped[bool] = mapped_column(default=True)
    rate_limit_rpm: Mapped[int] = mapped_column(default=120)
    health: Mapped[str] = mapped_column(default="unknown")
    health_detail: Mapped[str] = mapped_column(Text, default="")
    checked_at: Mapped[datetime | None]


class Model(OrgMixin, Base):
    __tablename__ = "models"
    __table_args__ = (UniqueConstraint("organization_id", "provider_id", "name"),)
    provider_id: Mapped[str] = fk("model_providers.id")
    name: Mapped[str]
    display_name: Mapped[str]
    capabilities: Mapped[list[Any]] = j(list)
    context_window: Mapped[int] = mapped_column(default=8192)
    max_output: Mapped[int] = mapped_column(default=1024)
    quality_tier: Mapped[int] = mapped_column(default=2)
    cost_input_per_m: Mapped[float | None]
    cost_output_per_m: Mapped[float | None]
    options: Mapped[dict[str, Any]] = j()
    enabled: Mapped[bool] = mapped_column(default=True)


class ModelRequest(OrgMixin, Base):
    __tablename__ = "model_requests"
    __table_args__ = (Index("ix_model_requests_org_time", "organization_id", "created_at"),)
    model_id: Mapped[str | None] = fk("models.id", "SET NULL")
    provider_kind: Mapped[str]
    model_name: Mapped[str]
    purpose: Mapped[str] = mapped_column(default="chat")
    execution_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False), index=True)
    user_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False), index=True)
    agent_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False), index=True)
    estimated: Mapped[bool] = mapped_column(default=False, server_default=text("false"))  # provider reported no usage
    trace_id: Mapped[str | None] = mapped_column(index=True)
    status: Mapped[str]
    error_code: Mapped[str | None]
    attempt: Mapped[int] = mapped_column(default=1)
    fallback_from: Mapped[str | None]
    input_tokens: Mapped[int] = mapped_column(default=0)
    output_tokens: Mapped[int] = mapped_column(default=0)
    cost_usd: Mapped[float | None]
    latency_ms: Mapped[float] = mapped_column(default=0)
    ttft_ms: Mapped[float | None]


# --- tools & MCP ------------------------------------------------------------------------------------------
class McpServer(OrgMixin, Base):
    __tablename__ = "mcp_servers"
    __table_args__ = (UniqueConstraint("organization_id", "name"),)
    name: Mapped[str]
    description: Mapped[str] = mapped_column(default="")
    transport: Mapped[str] = mapped_column(default="streamable_http")
    url: Mapped[str]
    auth_type: Mapped[str] = mapped_column(default="none")
    secret_name: Mapped[str | None]
    status: Mapped[str] = mapped_column(default="disconnected")
    status_detail: Mapped[str] = mapped_column(Text, default="")
    server_info: Mapped[dict[str, Any]] = j()
    resources: Mapped[list[Any]] = j(list)
    prompts: Mapped[list[Any]] = j(list)
    enabled: Mapped[bool] = mapped_column(default=True)
    last_connected_at: Mapped[datetime | None]


class Tool(OrgMixin, Base):
    __tablename__ = "tools"
    __table_args__ = (UniqueConstraint("organization_id", "name"),)
    name: Mapped[str]
    description: Mapped[str] = mapped_column(Text)
    kind: Mapped[str]  # builtin | rest | graphql | sql | filesystem | search | mcp
    input_schema: Mapped[dict[str, Any]] = j()
    config: Mapped[dict[str, Any]] = j()
    keywords: Mapped[list[Any]] = j(list)
    risk: Mapped[str] = mapped_column(default="low")
    requires_approval: Mapped[bool] = mapped_column(default=False)
    permission_code: Mapped[str] = mapped_column(default="tools.execute")
    timeout_s: Mapped[float] = mapped_column(default=20)
    mcp_server_id: Mapped[str | None] = fk("mcp_servers.id")
    enabled: Mapped[bool] = mapped_column(default=True)


class ToolExecution(OrgMixin, Base):
    __tablename__ = "tool_executions"
    tool_id: Mapped[str | None] = fk("tools.id", "SET NULL")
    tool_name: Mapped[str]
    user_id: Mapped[str | None] = fk("users.id", "SET NULL")
    execution_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False), index=True)
    trace_id: Mapped[str | None]
    arguments: Mapped[dict[str, Any]] = j()
    result_preview: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str]
    error_code: Mapped[str | None]
    error: Mapped[str | None] = mapped_column(Text)
    injection_flags: Mapped[list[Any]] = j(list)
    latency_ms: Mapped[float] = mapped_column(default=0)


# --- agents -----------------------------------------------------------------------------------------------
class Agent(OrgMixin, Base):
    __tablename__ = "agents"
    __table_args__ = (UniqueConstraint("organization_id", "slug"),)
    name: Mapped[str]
    slug: Mapped[str]
    description: Mapped[str] = mapped_column(Text, default="")
    domain: Mapped[str] = mapped_column(default="general")
    status: Mapped[str] = mapped_column(default="active")
    team_id: Mapped[str | None] = fk("teams.id", "SET NULL")
    current_version: Mapped[int] = mapped_column(default=1)
    created_by: Mapped[str | None] = fk("users.id", "SET NULL")
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())


class AgentVersion(OrgMixin, Base):
    __tablename__ = "agent_versions"
    __table_args__ = (UniqueConstraint("agent_id", "version"),)
    agent_id: Mapped[str] = fk("agents.id")
    version: Mapped[int]
    instructions: Mapped[str] = mapped_column(Text)
    model_settings: Mapped[dict[str, Any]] = j()
    tools: Mapped[list[Any]] = j(list)
    mcp_servers: Mapped[list[Any]] = j(list)
    memory_config: Mapped[dict[str, Any]] = j()
    context_config: Mapped[dict[str, Any]] = j()
    security_policy: Mapped[dict[str, Any]] = j()
    evaluation_profile: Mapped[dict[str, Any]] = j()
    execution_config: Mapped[dict[str, Any]] = j()
    changelog: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[str | None] = fk("users.id", "SET NULL")


class AgentDeployment(OrgMixin, Base):
    __tablename__ = "agent_deployments"
    __table_args__ = (UniqueConstraint("agent_id", "environment"),)
    agent_id: Mapped[str] = fk("agents.id")
    environment: Mapped[str]
    version: Mapped[int]
    published_by: Mapped[str | None] = fk("users.id", "SET NULL")


class AgentExecution(OrgMixin, Base):
    __tablename__ = "agent_executions"
    __table_args__ = (
        UniqueConstraint("organization_id", "idempotency_key"),
        Index("ix_agent_exec_org_time", "organization_id", "created_at"),
    )
    agent_id: Mapped[str] = fk("agents.id")
    version: Mapped[int]
    user_id: Mapped[str | None] = fk("users.id", "SET NULL")
    conversation_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False), index=True)
    parent_execution_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False), index=True)
    workflow_execution_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False), index=True)
    idempotency_key: Mapped[str | None]
    status: Mapped[str] = mapped_column(default="queued")
    input: Mapped[str] = mapped_column(Text)
    output: Mapped[str | None] = mapped_column(Text)
    citations: Mapped[list[Any]] = j(list)
    artifacts: Mapped[list[Any]] = j(list)
    routing: Mapped[dict[str, Any]] = j()
    state: Mapped[dict[str, Any]] = j()
    flags: Mapped[list[Any]] = j(list)
    overrides: Mapped[dict[str, Any]] = j()
    model_name: Mapped[str | None]
    input_tokens: Mapped[int] = mapped_column(default=0)
    output_tokens: Mapped[int] = mapped_column(default=0)
    cost_usd: Mapped[float | None]
    latency_ms: Mapped[float | None]
    ttft_ms: Mapped[float | None]
    tool_calls: Mapped[int] = mapped_column(default=0)
    error_code: Mapped[str | None]
    error: Mapped[str | None] = mapped_column(Text)
    trace_id: Mapped[str | None] = mapped_column(index=True)
    finished_at: Mapped[datetime | None]
    restricted: Mapped[bool] = mapped_column(default=False, server_default=text("false"))


class Conversation(OrgMixin, Base):
    __tablename__ = "conversations"
    agent_id: Mapped[str | None] = fk("agents.id")
    user_id: Mapped[str] = fk("users.id")
    title: Mapped[str] = mapped_column(default="New conversation")
    restricted: Mapped[bool] = mapped_column(default=False, server_default=text("false"))


class Message(OrgMixin, Base):
    __tablename__ = "messages"
    conversation_id: Mapped[str] = fk("conversations.id")
    role: Mapped[str]
    content: Mapped[str] = mapped_column(Text)
    execution_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False))


# --- workflows --------------------------------------------------------------------------------------------
class WorkflowDefinition(OrgMixin, Base):
    __tablename__ = "workflow_definitions"
    __table_args__ = (UniqueConstraint("organization_id", "name"),)
    name: Mapped[str]
    description: Mapped[str] = mapped_column(Text, default="")
    version: Mapped[int] = mapped_column(default=1)
    status: Mapped[str] = mapped_column(default="active")
    created_by: Mapped[str | None] = fk("users.id", "SET NULL")
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())


class WorkflowNode(OrgMixin, Base):
    __tablename__ = "workflow_nodes"
    __table_args__ = (UniqueConstraint("workflow_id", "node_key"),)
    workflow_id: Mapped[str] = fk("workflow_definitions.id")
    node_key: Mapped[str]
    type: Mapped[str]
    label: Mapped[str]
    config: Mapped[dict[str, Any]] = j()
    x: Mapped[float] = mapped_column(default=0)
    y: Mapped[float] = mapped_column(default=0)


class WorkflowEdge(OrgMixin, Base):
    __tablename__ = "workflow_edges"
    workflow_id: Mapped[str] = fk("workflow_definitions.id")
    source: Mapped[str]
    target: Mapped[str]
    branch: Mapped[str | None]


class WorkflowExecution(OrgMixin, Base):
    __tablename__ = "workflow_executions"
    __table_args__ = (UniqueConstraint("organization_id", "idempotency_key"),)
    workflow_id: Mapped[str] = fk("workflow_definitions.id")
    workflow_version: Mapped[int]
    definition: Mapped[dict[str, Any]] = j()
    user_id: Mapped[str | None] = fk("users.id", "SET NULL")
    idempotency_key: Mapped[str | None]
    status: Mapped[str] = mapped_column(default="queued")
    input: Mapped[dict[str, Any]] = j()
    output: Mapped[dict[str, Any]] = j()
    node_states: Mapped[dict[str, Any]] = j()
    cancel_requested: Mapped[bool] = mapped_column(default=False)
    error: Mapped[str | None] = mapped_column(Text)
    latency_ms: Mapped[float | None]
    trace_id: Mapped[str | None] = mapped_column(index=True)
    finished_at: Mapped[datetime | None]
    restricted: Mapped[bool] = mapped_column(default=False, server_default=text("false"))


class Approval(OrgMixin, Base):
    __tablename__ = "approvals"
    kind: Mapped[str]  # tool | workflow
    title: Mapped[str]
    payload: Mapped[dict[str, Any]] = j()
    status: Mapped[str] = mapped_column(default="pending")
    agent_execution_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False), index=True)
    workflow_execution_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False), index=True)
    node_key: Mapped[str | None]
    requested_by: Mapped[str | None] = fk("users.id", "SET NULL")
    decided_by: Mapped[str | None] = mapped_column(UUID(as_uuid=False))
    decided_at: Mapped[datetime | None]
    comment: Mapped[str] = mapped_column(Text, default="")


# --- knowledge --------------------------------------------------------------------------------------------
class KnowledgeBase(OrgMixin, Base):
    __tablename__ = "knowledge_bases"
    __table_args__ = (UniqueConstraint("organization_id", "name"),)
    name: Mapped[str]
    description: Mapped[str] = mapped_column(default="")
    team_id: Mapped[str | None] = fk("teams.id", "SET NULL")
    created_by: Mapped[str | None] = mapped_column(UUID(as_uuid=False))
    visibility: Mapped[str] = mapped_column(default="organization", server_default="organization")  # | restricted
    pipeline: Mapped[dict[str, Any]] = j()


class Document(OrgMixin, Base):
    __tablename__ = "documents"
    __table_args__ = (UniqueConstraint("knowledge_base_id", "content_hash"),)
    knowledge_base_id: Mapped[str] = fk("knowledge_bases.id")
    title: Mapped[str]
    source_type: Mapped[str]
    source_uri: Mapped[str] = mapped_column(default="")
    object_key: Mapped[str | None]
    content_hash: Mapped[str]
    size_bytes: Mapped[int] = mapped_column(default=0)
    status: Mapped[str] = mapped_column(default="queued")
    error: Mapped[str | None] = mapped_column(Text)
    meta: Mapped[dict[str, Any]] = j()
    chunk_count: Mapped[int] = mapped_column(default=0)
    uploaded_by: Mapped[str | None] = fk("users.id", "SET NULL")
    visibility: Mapped[str] = mapped_column(default="inherit", server_default="inherit")  # | restricted


class DocumentChunk(OrgMixin, Base):
    __tablename__ = "document_chunks"
    __table_args__ = (Index("ix_chunks_tsv", "tsv", postgresql_using="gin"),)
    document_id: Mapped[str] = fk("documents.id")
    knowledge_base_id: Mapped[str] = fk("knowledge_bases.id")
    ordinal: Mapped[int]
    heading: Mapped[str] = mapped_column(default="")
    content: Mapped[str] = mapped_column(Text)
    token_count: Mapped[int]
    meta: Mapped[dict[str, Any]] = j()
    tsv: Mapped[Any] = mapped_column(
        TSVECTOR, Computed("to_tsvector('english', heading || ' ' || content)", persisted=True)
    )


class Embedding(OrgMixin, Base):
    __tablename__ = "embeddings"
    __table_args__ = (
        Index("ix_embeddings_hnsw", "vector", postgresql_using="hnsw", postgresql_ops={"vector": "vector_cosine_ops"}),
    )
    chunk_id: Mapped[str] = mapped_column(ForeignKey("document_chunks.id", ondelete="CASCADE"), unique=True)
    model: Mapped[str]
    vector: Mapped[Any] = mapped_column(Vector(EMBED_DIM))


# --- memory -----------------------------------------------------------------------------------------------
class MemoryRecord(OrgMixin, Base):
    __tablename__ = "memory_records"
    __table_args__ = (
        CheckConstraint("type IN ('working','conversation','episodic','semantic','long_term','shared')", name="ck_memory_type"),
        CheckConstraint("type = 'shared' OR user_id IS NOT NULL", name="ck_memory_owner"),
        Index("ix_memory_hnsw", "vector", postgresql_using="hnsw", postgresql_ops={"vector": "vector_cosine_ops"}),
    )
    type: Mapped[str]
    user_id: Mapped[str | None] = fk("users.id")
    agent_id: Mapped[str | None] = fk("agents.id")
    conversation_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False), index=True)
    content: Mapped[str] = mapped_column(Text)
    vector: Mapped[Any] = mapped_column(Vector(EMBED_DIM), nullable=True)
    importance: Mapped[float] = mapped_column(default=0.5)
    provenance: Mapped[dict[str, Any]] = j()
    access_permission: Mapped[str | None]
    version: Mapped[int] = mapped_column(default=1)
    root_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False), index=True)
    superseded_by: Mapped[str | None] = mapped_column(UUID(as_uuid=False))
    expires_at: Mapped[datetime | None]
    last_accessed_at: Mapped[datetime | None]
    access_count: Mapped[int] = mapped_column(default=0)


# --- analytics --------------------------------------------------------------------------------------------
class DataSource(OrgMixin, Base):
    __tablename__ = "data_sources"
    __table_args__ = (UniqueConstraint("organization_id", "name"),)
    name: Mapped[str]
    kind: Mapped[str]
    description: Mapped[str] = mapped_column(default="")
    dsn_secret: Mapped[str]
    policy: Mapped[dict[str, Any]] = j()
    semantic_layer: Mapped[dict[str, Any]] = j()
    schema_cache: Mapped[dict[str, Any]] = j()
    schema_cached_at: Mapped[datetime | None]
    enabled: Mapped[bool] = mapped_column(default=True)


class SqlQuery(OrgMixin, Base):
    __tablename__ = "sql_queries"
    data_source_id: Mapped[str] = fk("data_sources.id")
    user_id: Mapped[str | None] = fk("users.id", "SET NULL")
    execution_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False), index=True)
    question: Mapped[str] = mapped_column(Text, default="")
    sql: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str]
    steps: Mapped[list[Any]] = j(list)
    columns: Mapped[list[Any]] = j(list)
    rows: Mapped[list[Any]] = j(list)
    row_count: Mapped[int] = mapped_column(default=0)
    estimated_cost: Mapped[float | None]
    latency_ms: Mapped[float | None]
    error: Mapped[str | None] = mapped_column(Text)
    result: Mapped[dict[str, Any]] = j()
    trace_id: Mapped[str | None]


class Insight(OrgMixin, Base):
    __tablename__ = "insights"
    query_id: Mapped[str | None] = fk("sql_queries.id")
    kind: Mapped[str]  # retrieved_fact | calculated_metric | statistical_estimate | model_interpretation | recommendation
    text: Mapped[str] = mapped_column(Text)
    evidence: Mapped[dict[str, Any]] = j()


# --- evaluation -------------------------------------------------------------------------------------------
class EvaluationDataset(OrgMixin, Base):
    __tablename__ = "evaluation_datasets"
    __table_args__ = (UniqueConstraint("organization_id", "name"),)
    name: Mapped[str]
    kind: Mapped[str]  # generation | retrieval | agent | sql
    description: Mapped[str] = mapped_column(default="")
    config: Mapped[dict[str, Any]] = j()


class EvaluationCase(OrgMixin, Base):
    __tablename__ = "evaluation_cases"
    dataset_id: Mapped[str] = fk("evaluation_datasets.id")
    ordinal: Mapped[int] = mapped_column(default=0)
    input: Mapped[str] = mapped_column(Text)
    expected: Mapped[dict[str, Any]] = j()
    tags: Mapped[list[Any]] = j(list)


class EvaluationRun(OrgMixin, Base):
    __tablename__ = "evaluation_runs"
    dataset_id: Mapped[str] = fk("evaluation_datasets.id")
    name: Mapped[str]
    mode: Mapped[str] = mapped_column(default="offline")
    target: Mapped[dict[str, Any]] = j()
    status: Mapped[str] = mapped_column(default="queued")
    summary: Mapped[dict[str, Any]] = j()
    comparison: Mapped[dict[str, Any]] = j()
    baseline_run_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False))
    error: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[str | None] = fk("users.id", "SET NULL")
    finished_at: Mapped[datetime | None]
    restricted: Mapped[bool] = mapped_column(default=False, server_default=text("false"))


class EvaluationResult(OrgMixin, Base):
    __tablename__ = "evaluation_results"
    run_id: Mapped[str] = fk("evaluation_runs.id")
    case_id: Mapped[str] = fk("evaluation_cases.id")
    output: Mapped[str] = mapped_column(Text, default="")
    scores: Mapped[dict[str, Any]] = j()
    passed: Mapped[bool] = mapped_column(default=False)
    failure_reasons: Mapped[list[Any]] = j(list)
    execution_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False))
    latency_ms: Mapped[float | None]
    tokens: Mapped[int] = mapped_column(default=0)


class HumanFeedback(OrgMixin, Base):
    __tablename__ = "human_feedback"
    execution_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False), index=True)
    result_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False), index=True)
    user_id: Mapped[str | None] = fk("users.id", "SET NULL")
    rating: Mapped[int]
    comment: Mapped[str] = mapped_column(Text, default="")


class JudgeCalibration(OrgMixin, Base):
    __tablename__ = "judge_calibrations"
    rubric_id: Mapped[str]
    model_name: Mapped[str]
    sample_size: Mapped[int]
    agreement: Mapped[float]
    kappa: Mapped[float]
    calibrated: Mapped[bool]
    details: Mapped[dict[str, Any]] = j()


# --- operations -------------------------------------------------------------------------------------------
class AuditEvent(OrgMixin, Base):
    __tablename__ = "audit_events"
    __table_args__ = (Index("ix_audit_org_time", "organization_id", "created_at"),)
    seq: Mapped[int]
    actor_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False))
    actor_email: Mapped[str] = mapped_column(default="")
    action: Mapped[str]
    resource_type: Mapped[str] = mapped_column(default="")
    resource_id: Mapped[str | None]
    outcome: Mapped[str] = mapped_column(default="success")
    details: Mapped[dict[str, Any]] = j()
    request_id: Mapped[str | None]
    occurred_at: Mapped[datetime]
    prev_hash: Mapped[str]
    hash: Mapped[str]


class UsageMetric(OrgMixin, Base):
    __tablename__ = "usage_metrics"
    __table_args__ = (UniqueConstraint("organization_id", "day", "model_name", "agent_key"),)
    day: Mapped[date] = mapped_column(Date)
    model_name: Mapped[str]
    agent_key: Mapped[str] = mapped_column(default="")
    requests: Mapped[int] = mapped_column(default=0)
    failures: Mapped[int] = mapped_column(default=0)
    input_tokens: Mapped[int] = mapped_column(default=0)
    output_tokens: Mapped[int] = mapped_column(default=0)
    cost_usd: Mapped[float] = mapped_column(default=0)
    unpriced_requests: Mapped[int] = mapped_column(default=0)


class Budget(OrgMixin, Base):
    __tablename__ = "budgets"
    __table_args__ = (UniqueConstraint("organization_id", "name"),)
    name: Mapped[str]
    scope: Mapped[str]  # organization | team | user | agent
    scope_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False), index=True)
    period: Mapped[str] = mapped_column(default="month")  # day | month, UTC
    limit_usd: Mapped[float | None]
    limit_tokens: Mapped[int | None] = mapped_column(BigInteger)
    mode: Mapped[str] = mapped_column(default="block")  # block | warn
    warn_percent: Mapped[int] = mapped_column(default=80)
    unpriced: Mapped[str] = mapped_column(default="allow")  # allow | block models without a price
    enabled: Mapped[bool] = mapped_column(default=True)
    created_by: Mapped[str | None] = mapped_column(UUID(as_uuid=False))


class BudgetUsage(OrgMixin, Base):
    __tablename__ = "budget_usage"
    __table_args__ = (UniqueConstraint("budget_id", "period_start"),)
    budget_id: Mapped[str] = fk("budgets.id")
    period_start: Mapped[date] = mapped_column(Date)
    cost_usd: Mapped[float] = mapped_column(default=0)
    tokens: Mapped[int] = mapped_column(BigInteger, default=0)
    requests: Mapped[int] = mapped_column(default=0)
    unpriced_requests: Mapped[int] = mapped_column(default=0)
    blocked_requests: Mapped[int] = mapped_column(default=0)
    alerted_percent: Mapped[int] = mapped_column(default=0)


class BudgetReservation(OrgMixin, Base):
    """Spend in flight. Counted against the limit so that simultaneous calls cannot overshoot it."""

    __tablename__ = "budget_reservations"
    budget_id: Mapped[str] = fk("budgets.id")
    period_start: Mapped[date] = mapped_column(Date)
    cost_usd: Mapped[float] = mapped_column(default=0)
    tokens: Mapped[int] = mapped_column(BigInteger, default=0)
    expires_at: Mapped[datetime]


class TraceSpan(OrgMixin, Base):
    __tablename__ = "trace_spans"
    __table_args__ = (Index("ix_spans_org_time", "organization_id", "started_at"),)
    trace_id: Mapped[str] = mapped_column(index=True)
    span_id: Mapped[str]
    parent_span_id: Mapped[str | None]
    name: Mapped[str]
    kind: Mapped[str]
    status: Mapped[str] = mapped_column(default="ok")
    started_at: Mapped[datetime]
    duration_ms: Mapped[float]
    attributes: Mapped[dict[str, Any]] = j()


class Job(OrgMixin, Base):
    __tablename__ = "jobs"
    __table_args__ = (
        Index("ix_jobs_runnable", "run_at", postgresql_where=text("status = 'queued'")),
    )
    kind: Mapped[str]
    payload: Mapped[dict[str, Any]] = j()
    status: Mapped[str] = mapped_column(default="queued")
    attempts: Mapped[int] = mapped_column(default=0)
    max_attempts: Mapped[int] = mapped_column(default=3)
    run_at: Mapped[datetime] = mapped_column(server_default=func.now())
    locked_until: Mapped[datetime | None]
    user_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False))
    error: Mapped[str | None] = mapped_column(Text)
    finished_at: Mapped[datetime | None]


class Webhook(OrgMixin, Base):
    __tablename__ = "webhooks"
    url: Mapped[str]
    events: Mapped[list[Any]] = j(list)
    secret_ciphertext: Mapped[str] = mapped_column(Text)
    enabled: Mapped[bool] = mapped_column(default=True)


class WebhookDelivery(OrgMixin, Base):
    __tablename__ = "webhook_deliveries"
    webhook_id: Mapped[str] = fk("webhooks.id")
    event: Mapped[str]
    payload: Mapped[dict[str, Any]] = j()
    status: Mapped[str] = mapped_column(default="queued")
    response_code: Mapped[int | None]
    attempts: Mapped[int] = mapped_column(default=0)


_ = (Boolean, Float, Integer, LargeBinary, String)  # re-exported for migrations
