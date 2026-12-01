"""Builds the demo analytics warehouse and operational telemetry. Deterministic, anchored to today so that
'previous quarter' always has data. All companies, people and figures are fictional.

Two things are planted for the scenarios to find, and are documented in docs/06-scenarios.md:
  * an EMEA-driven revenue fall two quarters ago, with recovery;
  * a checkout latency incident caused by a dropped index, starting 26 hours before the data ends.
"""

from __future__ import annotations

import random
from datetime import UTC, date, datetime, timedelta

import asyncpg

from app.core.config import get_settings

DDL = """
DROP TABLE IF EXISTS order_items, orders, customers, products, ops_logs, ops_metrics, ops_query_stats, ops_changes CASCADE;
CREATE TABLE products(product_id int PRIMARY KEY, name text NOT NULL, category text NOT NULL, unit_cost numeric(10,2) NOT NULL);
CREATE TABLE customers(customer_id int PRIMARY KEY, name text NOT NULL, email text, phone text, region text NOT NULL,
  segment text NOT NULL, signup_date date NOT NULL);
CREATE TABLE orders(order_id int PRIMARY KEY, customer_id int NOT NULL REFERENCES customers, order_date date NOT NULL,
  channel text NOT NULL, status text NOT NULL);
CREATE TABLE order_items(order_item_id int PRIMARY KEY, order_id int NOT NULL REFERENCES orders, product_id int NOT NULL REFERENCES products,
  quantity int NOT NULL, unit_price numeric(10,2) NOT NULL, discount numeric(4,2) NOT NULL);
CREATE TABLE ops_logs(id int PRIMARY KEY, ts timestamp NOT NULL, service text, level text, message text);
CREATE TABLE ops_metrics(ts timestamp NOT NULL, service text, metric text, value double precision);
CREATE TABLE ops_query_stats(ts timestamp NOT NULL, fingerprint text, calls int, mean_ms double precision, rows_examined bigint, plan text);
CREATE TABLE ops_changes(ts timestamp NOT NULL, change text, author text);
CREATE INDEX ON orders(order_date); CREATE INDEX ON order_items(order_id); CREATE INDEX ON ops_metrics(metric, service, ts);
CREATE INDEX ON ops_logs(ts);
"""
CATS = {"Sensors": ["Lumen S1", "Lumen S2", "Lumen S4", "Tide Probe", "Tide Probe XL", "Vireo Cam", "Vireo Cam Pro", "Pulse Tag"],
        "Gateways": ["Arc Gateway", "Arc Gateway Pro", "Relay Node", "Relay Node Mini", "Mesh Bridge", "Edge Box 2"],
        "Software": ["Insight Basic", "Insight Plus", "Insight Enterprise", "Fleet Manager", "Alerting Pack", "Audit Vault"],
        "Services": ["Onboarding", "Site Survey", "Priority Support", "Field Training", "Annual Calibration"]}
PRICE = {"Sensors": (80, 420), "Gateways": (350, 1400), "Software": (200, 2600), "Services": (150, 1800)}


def quarter_start(d: date) -> date:
    return date(d.year, 3 * ((d.month - 1) // 3) + 1, 1)


def shift_quarter(d: date, n: int) -> date:
    m = d.year * 12 + d.month - 1 + 3 * n
    return date(m // 12, m % 12 + 1, 1)


async def build(url: str | None = None, today: date | None = None, scale: float = 1.0) -> dict[str, int]:
    rng = random.Random(20240607)
    today = today or datetime.now(UTC).date()
    conn = await asyncpg.connect((url or get_settings().analytics_admin_url).replace("+asyncpg", ""))
    try:
        await conn.execute(DDL)
        products, pid = [], 0
        prices: dict[int, float] = {}
        for cat, names in CATS.items():
            for n in names:
                pid += 1
                price = round(rng.uniform(*PRICE[cat]), 2)
                prices[pid] = price
                products.append((pid, n, cat, round(price * rng.uniform(0.35, 0.6), 2)))
        regions = ["North America", "EMEA", "APAC", "Latin America"]
        customers = []
        for i in range(1, 421):
            customers.append((i, f"Customer {i:03d}", f"buyer{i}@customer{i:03d}.example", f"+1 555-01{i % 100:02d}",
                              rng.choices(regions, [42, 30, 19, 9])[0], rng.choices(["Enterprise", "Mid-market", "Small business"], [25, 40, 35])[0],
                              today - timedelta(days=rng.randint(200, 1600))))
        by_region = {r: [c[0] for c in customers if c[4] == r] for r in regions}
        orders, items = [], []
        oid = iid = 0
        cur = quarter_start(today)
        weights = [rng.uniform(0.5, 2.2) for _ in prices]
        for q in range(-8, 1):
            start, end = shift_quarter(cur, q), shift_quarter(cur, q + 1)
            days = (end - start).days
            live = (min(end, today + timedelta(days=1)) - start).days
            base = 900 * scale * (1.025 ** (q + 8))
            for r, share in zip(regions, (0.44, 0.31, 0.17, 0.08), strict=True):
                factor = 0.32 if q == -2 and r == "EMEA" else 0.93 if q == -2 else 1.0
                for _ in range(int(base * share * factor * live / days)):
                    oid += 1
                    orders.append((oid, rng.choice(by_region[r]), start + timedelta(days=rng.randrange(live)),
                                   rng.choices(["Direct", "Partner", "Online"], [45, 30, 25])[0],
                                   rng.choices(["completed", "cancelled", "returned"], [93, 4, 3])[0]))
                    for p in rng.choices(list(prices), weights, k=rng.choice([1, 1, 2, 2, 3])):
                        iid += 1
                        items.append((iid, oid, p, rng.choice([1, 1, 1, 2, 2, 3, 5]), prices[p], rng.choice([0, 0, 0, 0.05, 0.1, 0.15])))
        await conn.copy_records_to_table("products", records=products)
        await conn.copy_records_to_table("customers", records=customers)
        await conn.copy_records_to_table("orders", records=orders)
        await conn.copy_records_to_table("order_items", records=items)

        end = datetime.now(UTC).replace(tzinfo=None, minute=0, second=0, microsecond=0)
        onset = end - timedelta(hours=26)
        metrics, logs, stats = [], [], []
        base_m = {"checkout-api": {"p95_latency_ms": 182, "requests_per_min": 940, "error_rate": 0.2, "cpu_percent": 41, "db_connections": 34},
                  "catalog-api": {"p95_latency_ms": 96, "requests_per_min": 2100, "error_rate": 0.1, "cpu_percent": 37, "db_connections": 22},
                  "payments-api": {"p95_latency_ms": 240, "requests_per_min": 410, "error_rate": 0.15, "cpu_percent": 29, "db_connections": 18}}
        effect = {("checkout-api", "p95_latency_ms"): 5.4, ("checkout-api", "error_rate"): 19, ("checkout-api", "db_connections"): 2.8,
                  ("checkout-api", "requests_per_min"): 0.94, ("payments-api", "p95_latency_ms"): 1.12}
        lid = 0
        for h in range(14 * 24):
            ts = end - timedelta(hours=14 * 24 - 1 - h)
            hot = ts >= onset
            daily = 1 + 0.12 * ((ts.hour - 12) / 12)
            for svc, ms in base_m.items():
                for name, v in ms.items():
                    k = effect.get((svc, name), 1.0) if hot else 1.0
                    metrics.append((ts, svc, name, round(v * k * daily * rng.gauss(1, 0.05), 3)))
            for svc in base_m:
                for _ in range(rng.choice([0, 0, 1])):
                    lid += 1
                    logs.append((lid, ts + timedelta(seconds=rng.randrange(3600)), svc, "WARN", "Retrying upstream request after transient network reset"))
            if rng.random() < 0.05:
                lid += 1
                logs.append((lid, ts, "payments-api", "ERROR", "Card processor returned 502"))
            if hot:
                for _ in range(rng.randint(14, 24)):
                    lid += 1
                    logs.append((lid, ts + timedelta(seconds=rng.randrange(3600)), "checkout-api", "ERROR", "Timeout waiting for connection from pool orders-db"))
                for _ in range(rng.randint(6, 12)):
                    lid += 1
                    logs.append((lid, ts + timedelta(seconds=rng.randrange(3600)), "checkout-api", "WARN", "Slow query: orders lookup by customer_ref took over 1000 ms"))
            for fp, b, rows, plan, slow in (
                    ("SELECT * FROM orders WHERE customer_ref = $1", 9, 14, "Index Scan using orders_customer_ref_idx", (1380, 4_100_000, "Seq Scan on orders")),
                    ("SELECT * FROM carts WHERE id = $1", 2, 1, "Index Scan using carts_pkey", None),
                    ("INSERT INTO payments (...)", 5, 1, "Insert on payments", None),
                    ("SELECT sku, price FROM catalog WHERE sku = ANY($1)", 12, 40, "Bitmap Heap Scan on catalog", None)):
                m, r, pl = slow if hot and slow else (b, rows, plan)
                stats.append((ts, fp, rng.randint(800, 1200), round(m * rng.gauss(1, 0.06), 2), int(r * rng.gauss(1, 0.02)), pl))
        changes = [(onset - timedelta(minutes=35), "Migration 0187: drop index orders_customer_ref_idx, create orders_ref_v2_idx (build failed, left invalid)", "deploy-bot"),
                   (end - timedelta(days=3, hours=4), "catalog-api 4.12.0 released", "deploy-bot"),
                   (end - timedelta(days=6), "payments-api config: retry budget 2 to 3", "r.osei"),
                   (end - timedelta(days=9), "checkout-api 7.3.1 released", "deploy-bot")]
        await conn.copy_records_to_table("ops_logs", records=logs)
        await conn.copy_records_to_table("ops_metrics", records=metrics)
        await conn.copy_records_to_table("ops_query_stats", records=stats)
        await conn.copy_records_to_table("ops_changes", records=changes)
        await conn.execute("""DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='analytics_ro') THEN
            GRANT USAGE ON SCHEMA public TO analytics_ro; GRANT SELECT ON ALL TABLES IN SCHEMA public TO analytics_ro;
            REVOKE CREATE ON SCHEMA public FROM PUBLIC; END IF; END $$; ANALYZE;""")
        return {"orders": len(orders), "items": len(items), "metrics": len(metrics), "logs": len(logs)}
    finally:
        await conn.close()


REV = "SUM(oi.quantity * oi.unit_price * (1 - oi.discount))"
JOIN = "FROM orders o JOIN order_items oi ON oi.order_id = o.order_id"
DONE = "o.status = 'completed'"
SEMANTIC = {
    "tables": {"orders": "one row per sales order: date, channel, status", "order_items": "order lines: quantity, unit price, discount, revenue, sales",
               "products": "product catalog: name, category, cost", "customers": "buyers: region, segment, signup"},
    "glossary": {"revenue": f"{REV} over order_items oi joined to orders o, only where {DONE}",
                 "sales": f"same as revenue: {REV} from order_items oi where {DONE}",
                 "average order value": f"{REV} / COUNT(DISTINCT o.order_id) from orders o and order_items oi",
                 "previous quarter": "o.order_date >= date_trunc('quarter', CURRENT_DATE) - INTERVAL '3 months' AND o.order_date < date_trunc('quarter', CURRENT_DATE)",
                 "margin": "SUM(oi.quantity * (oi.unit_price * (1 - oi.discount) - p.unit_cost)) joining products p and order_items oi",
                 "region": "customers.region: North America, EMEA, APAC, Latin America",
                 "cancelled orders": "orders.status = 'cancelled'"},
    "required_filters": {t: {"column": "status", "value": "completed"} for t in ("revenue", "sales")},
    "verified_queries": [
        {"question": "Show the top 10 products by revenue for the previous quarter.",
         "sql": f"SELECT p.name, {REV} AS revenue {JOIN} JOIN products p ON p.product_id = oi.product_id WHERE {DONE} AND o.order_date >= date_trunc('quarter', CURRENT_DATE) - INTERVAL '3 months' AND o.order_date < date_trunc('quarter', CURRENT_DATE) GROUP BY p.name ORDER BY revenue DESC LIMIT 10"},
        {"question": "Compare revenue across the last four quarters.",
         "sql": f"SELECT CAST(date_trunc('quarter', o.order_date) AS DATE) AS quarter, {REV} AS revenue {JOIN} WHERE {DONE} AND o.order_date >= date_trunc('quarter', CURRENT_DATE) - INTERVAL '12 months' AND o.order_date < date_trunc('quarter', CURRENT_DATE) GROUP BY 1 ORDER BY 1"},
        {"question": "Which region had the highest revenue last year?",
         "sql": f"SELECT c.region, {REV} AS revenue {JOIN} JOIN customers c ON c.customer_id = o.customer_id WHERE {DONE} AND o.order_date >= date_trunc('year', CURRENT_DATE) - INTERVAL '1 year' AND o.order_date < date_trunc('year', CURRENT_DATE) GROUP BY c.region ORDER BY revenue DESC"},
        {"question": "How many orders were placed per month over the last 12 months?",
         "sql": "SELECT CAST(date_trunc('month', o.order_date) AS DATE) AS month, COUNT(*) AS orders FROM orders o WHERE o.order_date >= date_trunc('month', CURRENT_DATE) - INTERVAL '12 months' GROUP BY 1 ORDER BY 1"},
        {"question": "What is the average order value by channel?",
         "sql": f"SELECT o.channel, {REV} / COUNT(DISTINCT o.order_id) AS average_order_value {JOIN} WHERE {DONE} GROUP BY o.channel ORDER BY 2 DESC"},
    ],
}
