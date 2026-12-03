"""Spend budgets, multi-factor sign-in, invitations, email, and document permissions

Revision ID: 0003
Revises: 0002
"""
import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

# Written out, not derived from the models, so a later model change cannot alter this migration.
TABLES: dict[str, list[str]] = {
    "user_mfa": [
        """CREATE TABLE user_mfa (
            user_id UUID NOT NULL,
            secret_ciphertext TEXT NOT NULL,
            enabled_at TIMESTAMP WITH TIME ZONE,
            last_step BIGINT NOT NULL,
            failures INTEGER NOT NULL,
            locked_until TIMESTAMP WITH TIME ZONE,
            organization_id UUID NOT NULL,
            id UUID NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT clock_timestamp() NOT NULL,
            PRIMARY KEY (id),
            UNIQUE (user_id),
            FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE,
            FOREIGN KEY(organization_id) REFERENCES organizations (id) ON DELETE CASCADE
        )""",
        """CREATE INDEX ix_user_mfa_organization_id ON user_mfa (organization_id)""",
    ],
    "mfa_recovery_codes": [
        """CREATE TABLE mfa_recovery_codes (
            user_id UUID NOT NULL,
            code_hash VARCHAR NOT NULL,
            used_at TIMESTAMP WITH TIME ZONE,
            organization_id UUID NOT NULL,
            id UUID NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT clock_timestamp() NOT NULL,
            PRIMARY KEY (id),
            FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE,
            UNIQUE (code_hash),
            FOREIGN KEY(organization_id) REFERENCES organizations (id) ON DELETE CASCADE
        )""",
        """CREATE INDEX ix_mfa_recovery_codes_organization_id ON mfa_recovery_codes (organization_id)""",
        """CREATE INDEX ix_mfa_recovery_codes_user_id ON mfa_recovery_codes (user_id)""",
    ],
    "auth_tokens": [
        """CREATE TABLE auth_tokens (
            purpose VARCHAR NOT NULL,
            token_hash VARCHAR NOT NULL,
            user_id UUID,
            email VARCHAR NOT NULL,
            data JSONB DEFAULT '{}' NOT NULL,
            created_by UUID,
            expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
            used_at TIMESTAMP WITH TIME ZONE,
            organization_id UUID NOT NULL,
            id UUID NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT clock_timestamp() NOT NULL,
            PRIMARY KEY (id),
            UNIQUE (token_hash),
            FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE,
            FOREIGN KEY(organization_id) REFERENCES organizations (id) ON DELETE CASCADE
        )""",
        """CREATE INDEX ix_auth_tokens_organization_id ON auth_tokens (organization_id)""",
        """CREATE INDEX ix_auth_tokens_user_id ON auth_tokens (user_id)""",
    ],
    "email_messages": [
        """CREATE TABLE email_messages (
            to_address VARCHAR NOT NULL,
            kind VARCHAR NOT NULL,
            subject VARCHAR NOT NULL,
            body_ciphertext TEXT,
            status VARCHAR NOT NULL,
            error TEXT,
            sent_at TIMESTAMP WITH TIME ZONE,
            organization_id UUID NOT NULL,
            id UUID NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT clock_timestamp() NOT NULL,
            PRIMARY KEY (id),
            FOREIGN KEY(organization_id) REFERENCES organizations (id) ON DELETE CASCADE
        )""",
        """CREATE INDEX ix_email_messages_organization_id ON email_messages (organization_id)""",
    ],
    "access_grants": [
        """CREATE TABLE access_grants (
            resource_type VARCHAR NOT NULL,
            resource_id UUID NOT NULL,
            subject_type VARCHAR NOT NULL,
            subject_id UUID NOT NULL,
            granted_by UUID,
            organization_id UUID NOT NULL,
            id UUID NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT clock_timestamp() NOT NULL,
            PRIMARY KEY (id),
            UNIQUE (resource_type, resource_id, subject_type, subject_id),
            FOREIGN KEY(organization_id) REFERENCES organizations (id) ON DELETE CASCADE
        )""",
        """CREATE INDEX ix_access_grants_organization_id ON access_grants (organization_id)""",
        """CREATE INDEX ix_access_grants_resource ON access_grants (resource_id)""",
    ],
    "restricted_traces": [
        """CREATE TABLE restricted_traces (
            trace_id VARCHAR NOT NULL,
            user_id UUID,
            organization_id UUID NOT NULL,
            id UUID NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT clock_timestamp() NOT NULL,
            PRIMARY KEY (id),
            UNIQUE (organization_id, trace_id),
            FOREIGN KEY(organization_id) REFERENCES organizations (id) ON DELETE CASCADE
        )""",
        """CREATE INDEX ix_restricted_traces_organization_id ON restricted_traces (organization_id)""",
    ],
    "budgets": [
        """CREATE TABLE budgets (
            name VARCHAR NOT NULL,
            scope VARCHAR NOT NULL,
            scope_id UUID,
            period VARCHAR NOT NULL,
            limit_usd FLOAT,
            limit_tokens BIGINT,
            mode VARCHAR NOT NULL,
            warn_percent INTEGER NOT NULL,
            unpriced VARCHAR NOT NULL,
            enabled BOOLEAN NOT NULL,
            created_by UUID,
            organization_id UUID NOT NULL,
            id UUID NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT clock_timestamp() NOT NULL,
            PRIMARY KEY (id),
            UNIQUE (organization_id, name),
            FOREIGN KEY(organization_id) REFERENCES organizations (id) ON DELETE CASCADE
        )""",
        """CREATE INDEX ix_budgets_organization_id ON budgets (organization_id)""",
        """CREATE INDEX ix_budgets_scope_id ON budgets (scope_id)""",
    ],
    "budget_usage": [
        """CREATE TABLE budget_usage (
            budget_id UUID NOT NULL,
            period_start DATE NOT NULL,
            cost_usd FLOAT NOT NULL,
            tokens BIGINT NOT NULL,
            requests INTEGER NOT NULL,
            unpriced_requests INTEGER NOT NULL,
            blocked_requests INTEGER NOT NULL,
            alerted_percent INTEGER NOT NULL,
            organization_id UUID NOT NULL,
            id UUID NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT clock_timestamp() NOT NULL,
            PRIMARY KEY (id),
            UNIQUE (budget_id, period_start),
            FOREIGN KEY(budget_id) REFERENCES budgets (id) ON DELETE CASCADE,
            FOREIGN KEY(organization_id) REFERENCES organizations (id) ON DELETE CASCADE
        )""",
        """CREATE INDEX ix_budget_usage_budget_id ON budget_usage (budget_id)""",
        """CREATE INDEX ix_budget_usage_organization_id ON budget_usage (organization_id)""",
    ],
    "budget_reservations": [
        """CREATE TABLE budget_reservations (
            budget_id UUID NOT NULL,
            period_start DATE NOT NULL,
            cost_usd FLOAT NOT NULL,
            tokens BIGINT NOT NULL,
            expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
            organization_id UUID NOT NULL,
            id UUID NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT clock_timestamp() NOT NULL,
            PRIMARY KEY (id),
            FOREIGN KEY(budget_id) REFERENCES budgets (id) ON DELETE CASCADE,
            FOREIGN KEY(organization_id) REFERENCES organizations (id) ON DELETE CASCADE
        )""",
        """CREATE INDEX ix_budget_reservations_budget_id ON budget_reservations (budget_id)""",
        """CREATE INDEX ix_budget_reservations_organization_id ON budget_reservations (organization_id)""",
    ],
}
COLUMNS = [
    ("refresh_tokens", "auth_level varchar NOT NULL DEFAULT 'password'"),
    ("model_requests", "user_id uuid"), ("model_requests", "agent_id uuid"),
    ("model_requests", "estimated boolean NOT NULL DEFAULT false"),
    ("agent_executions", "restricted boolean NOT NULL DEFAULT false"),
    ("workflow_executions", "restricted boolean NOT NULL DEFAULT false"),
    ("evaluation_runs", "restricted boolean NOT NULL DEFAULT false"),
    ("conversations", "restricted boolean NOT NULL DEFAULT false"),
    ("knowledge_bases", "created_by uuid"), ("knowledge_bases", "visibility varchar NOT NULL DEFAULT 'organization'"),
    ("documents", "visibility varchar NOT NULL DEFAULT 'inherit'"),
]
ORG = "nullif(current_setting('app.org_id', true), '')::uuid"
USER = "nullif(current_setting('app.user_id', true), '')::uuid"
# Access rules run in the database as well as in the query layer. A session without a user is a platform path (ingestion,
# retention, access management), which the service layer guards with permissions.
GRANTED = f"""EXISTS (SELECT 1 FROM access_grants g WHERE g.resource_type = '{{kind}}' AND g.resource_id = {{id}} AND (
    (g.subject_type = 'user' AND g.subject_id = {USER})
    OR (g.subject_type = 'team' AND g.subject_id IN (SELECT team_id FROM team_members WHERE user_id = {USER}))
    OR (g.subject_type = 'role' AND g.subject_id IN (SELECT role_id FROM user_roles WHERE user_id = {USER}))))"""
KB_RULE = f"""{USER} IS NULL OR visibility = 'organization' OR created_by = {USER}
    OR {GRANTED.format(kind='knowledge_base', id='knowledge_bases.id')}"""
# The inner reads of knowledge_bases and documents are themselves subject to these policies.
DOC_RULE = f"""{USER} IS NULL OR (knowledge_base_id IN (SELECT k.id FROM knowledge_bases k) AND (
    visibility = 'inherit' OR uploaded_by = {USER} OR {GRANTED.format(kind='document', id='documents.id')}))"""
CHUNK_RULE = f"{USER} IS NULL OR document_id IN (SELECT d.id FROM documents d)"


def upgrade() -> None:
    bind = op.get_bind()
    for name, statements in TABLES.items():
        for ddl in statements:
            op.execute(ddl)
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {name} TO eiaop_app")
        op.execute(f"ALTER TABLE {name} ENABLE ROW LEVEL SECURITY")
        op.execute(f"CREATE POLICY tenant_isolation ON {name} USING (organization_id = {ORG}) WITH CHECK (organization_id = {ORG})")
    for table, ddl in COLUMNS:
        op.execute(f"ALTER TABLE {table} ADD COLUMN {ddl}")
    op.execute("CREATE INDEX ix_model_requests_user_id ON model_requests (user_id)")
    op.execute("CREATE INDEX ix_model_requests_agent_id ON model_requests (agent_id)")
    op.execute("UPDATE model_requests m SET user_id = e.user_id, agent_id = e.agent_id FROM agent_executions e WHERE e.id = m.execution_id")
    for table, rule in (("knowledge_bases", KB_RULE), ("documents", DOC_RULE), ("document_chunks", CHUNK_RULE)):
        op.execute(f"CREATE POLICY access_control ON {table} AS RESTRICTIVE FOR SELECT USING ({rule})")
    perms = [("budgets.manage", "Set spending limits"), ("knowledge.admin", "Manage who can read any document")]
    for code, desc in perms:
        bind.execute(sa.text("INSERT INTO permissions (code, description) VALUES (:c, :d) ON CONFLICT DO NOTHING"), {"c": code, "d": desc})
        bind.execute(sa.text("""INSERT INTO role_permissions (id, organization_id, role_id, permission_code)
            SELECT gen_random_uuid(), organization_id, id, :c FROM roles WHERE is_system AND name = 'Administrator'
            ON CONFLICT DO NOTHING"""), {"c": code})


def downgrade() -> None:
    for table in ("document_chunks", "documents", "knowledge_bases"):
        op.execute(f"DROP POLICY access_control ON {table}")
    op.execute("DELETE FROM role_permissions WHERE permission_code IN ('budgets.manage', 'knowledge.admin')")
    op.execute("DELETE FROM permissions WHERE code IN ('budgets.manage', 'knowledge.admin')")
    for table, ddl in COLUMNS:
        op.execute(f"ALTER TABLE {table} DROP COLUMN {ddl.split()[0]}")
    for name in reversed(TABLES):
        op.execute(f"DROP TABLE {name}")
