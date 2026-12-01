import pytest

from app.analytics.sql_guard import GuardPolicy, validate_sql
from app.core.errors import PolicyViolation, ValidationFailed

SCHEMA = {"customers": {"id": "int", "email": "text", "region": "text"},
          "orders": {"id": "int", "customer_id": "int", "total": "float", "placed": "date"}}
POLICY = GuardPolicy({"customers", "orders"}, {"customers.email"}, row_limit=100)

ALLOWED = [
    "SELECT region, SUM(total) FROM customers c JOIN orders o ON o.customer_id = c.id GROUP BY 1",
    "SELECT COUNT(*) FROM customers",
    "WITH r AS (SELECT region, COUNT(*) AS n FROM customers GROUP BY 1) SELECT region, n FROM r ORDER BY n DESC",
    "SELECT date_trunc('quarter', placed) AS q, SUM(total) FROM orders GROUP BY 1",
    "SELECT region, COUNT(*) AS customers FROM customers GROUP BY region ORDER BY customers DESC",
    "SELECT id, total, AVG(total) OVER (PARTITION BY customer_id) FROM orders",
]
DENIED = [
    "DELETE FROM customers", "UPDATE orders SET total = 0", "INSERT INTO orders VALUES (1)", "DROP TABLE orders",
    "TRUNCATE orders", "SELECT 1; DROP TABLE customers", "SELECT id INTO x FROM customers",
    "SELECT id FROM customers FOR UPDATE", "WITH d AS (DELETE FROM customers RETURNING id) SELECT * FROM d",
    "SELECT pg_sleep(10) FROM customers", "SELECT pg_read_file('/etc/passwd') FROM orders", "SELECT version() FROM orders",
    "SELECT current_user FROM orders", "SELECT * FROM pg_shadow", "SELECT table_name FROM information_schema.tables",
    "SELECT id FROM generate_series(1, 10) id", "COPY customers TO '/tmp/x'", "SELECT set_config('a', 'b', false) FROM orders",
    "SELECT lo_import('/etc/passwd') FROM orders", "SELECT dblink('x', 'y') FROM orders", "GRANT ALL ON orders TO public",
    # sensitive column lineage
    "SELECT email FROM customers", "SELECT * FROM customers", "SELECT c.* FROM customers c",
    "SELECT email FROM (SELECT * FROM customers) x", "WITH a AS (SELECT email AS e FROM customers) SELECT e FROM a",
    "SELECT id FROM customers WHERE email LIKE 'a%'", "SELECT id FROM customers ORDER BY (SELECT MAX(email) FROM customers)",
    "SELECT o.id, (SELECT email FROM customers c WHERE c.id = o.customer_id) FROM orders o",
    "SELECT id FROM orders o WHERE EXISTS (SELECT 1 FROM customers c WHERE c.id = o.customer_id AND c.email = 'x')",
    "SELECT id FROM orders UNION SELECT LENGTH(email) FROM customers",
    # whole-row and renaming tricks
    "SELECT c FROM customers c", "SELECT (c).email FROM customers c", "SELECT row_to_json(c) FROM customers c",
    "SELECT STRING_AGG(customers::text, ',') FROM customers", "SELECT COUNT(customers.*) FROM customers",
    "SELECT region FROM customers ORDER BY customers", "SELECT id AS x FROM customers ORDER BY LENGTH(customers::text)",
    "SELECT COUNT(*) AS customers FROM customers GROUP BY customers", "SELECT a FROM customers AS t(i, a, b)", "SELECT x FROM (SELECT * FROM customers) x", "SELECT ctid FROM orders",
]


@pytest.mark.parametrize("sql", ALLOWED)
def test_allowed(sql: str) -> None:
    out = validate_sql(sql, "postgres", SCHEMA, POLICY)
    assert "LIMIT 100" in out.sql


@pytest.mark.parametrize("sql", DENIED)
def test_denied(sql: str) -> None:
    with pytest.raises((PolicyViolation, ValidationFailed)):
        validate_sql(sql, "postgres", SCHEMA, POLICY)


def test_syntax_error_is_validation() -> None:
    with pytest.raises(ValidationFailed):
        validate_sql("SELEC region FRM customers", "postgres", SCHEMA, POLICY)


def test_limit_is_lowered_never_raised() -> None:
    assert "LIMIT 5" in validate_sql("SELECT id FROM orders LIMIT 5", "postgres", SCHEMA, POLICY).sql
    assert "LIMIT 100" in validate_sql("SELECT id FROM orders LIMIT 9999", "postgres", SCHEMA, POLICY).sql


def test_permission_unlocks_sensitive() -> None:
    pol = GuardPolicy({"customers"}, {"customers.email"}, allow_sensitive=True)
    assert "customers.email" in validate_sql("SELECT email FROM customers", "postgres", SCHEMA, pol).columns


@pytest.mark.parametrize("dialect", ["postgres", "mysql", "sqlite"])
def test_dialects(dialect: str) -> None:
    validate_sql("SELECT region, COUNT(*) FROM customers GROUP BY region", dialect, SCHEMA, POLICY)
    with pytest.raises(PolicyViolation):
        validate_sql("SELECT email FROM customers", dialect, SCHEMA, POLICY)
