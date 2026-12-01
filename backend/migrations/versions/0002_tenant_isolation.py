"""Row-level security and application role grants

Revision ID: 0002
Revises: 0001
"""
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

# Written as a catalog query so a new tenant table cannot be forgotten within this migration.
ENABLE = """
DO $$
DECLARE t record;
BEGIN
  FOR t IN SELECT table_name FROM information_schema.columns
           WHERE table_schema = 'public' AND column_name = 'organization_id' LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t.table_name);
    EXECUTE format($p$CREATE POLICY tenant_isolation ON %I
      USING (organization_id = nullif(current_setting('app.org_id', true), '')::uuid)
      WITH CHECK (organization_id = nullif(current_setting('app.org_id', true), '')::uuid)$p$, t.table_name);
  END LOOP;
END $$;
"""


def upgrade() -> None:
    op.execute("GRANT USAGE ON SCHEMA public TO eiaop_app")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO eiaop_app")
    op.execute("ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO eiaop_app")
    op.execute(ENABLE)
    op.execute("ALTER TABLE organizations ENABLE ROW LEVEL SECURITY")
    op.execute("CREATE POLICY tenant_isolation ON organizations "
               "USING (id = nullif(current_setting('app.org_id', true), '')::uuid)")
    # The audit log is append-only for the application role; permissions and schema history are read-only.
    op.execute("REVOKE UPDATE, DELETE ON audit_events FROM eiaop_app")
    op.execute("REVOKE INSERT, UPDATE, DELETE ON permissions FROM eiaop_app")
    op.execute("REVOKE ALL ON alembic_version FROM eiaop_app")
    op.execute("REVOKE INSERT, DELETE ON organizations FROM eiaop_app")


def downgrade() -> None:
    op.execute("""DO $$ DECLARE t record; BEGIN
      FOR t IN SELECT tablename FROM pg_policies WHERE policyname = 'tenant_isolation' LOOP
        EXECUTE format('DROP POLICY tenant_isolation ON %I', t.tablename);
        EXECUTE format('ALTER TABLE %I DISABLE ROW LEVEL SECURITY', t.tablename);
      END LOOP; END $$;""")
