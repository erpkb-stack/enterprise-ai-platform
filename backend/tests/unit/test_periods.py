from datetime import date

import pytest

from app.analytics.periods import check_periods, exact_division, periods, time_guidance, without_time
from app.analytics.service import pick_examples
from app.core.errors import ValidationFailed


@pytest.mark.parametrize(("question", "start", "end"), [
    ("revenue in 2025", date(2025, 1, 1), date(2026, 1, 1)),
    ("revenue in Q3 2025", date(2025, 7, 1), date(2025, 10, 1)),
    ("revenue in the fourth quarter of 2024", date(2024, 10, 1), date(2025, 1, 1)),
    ("orders in the second half of 2025", date(2025, 7, 1), date(2026, 1, 1)),
    ("orders in H1 2026", date(2026, 1, 1), date(2026, 7, 1)),
    ("orders in March 2026", date(2026, 3, 1), date(2026, 4, 1)),
    ("orders in Dec 2025", date(2025, 12, 1), date(2026, 1, 1)),
    ("orders in Sept 2025", date(2025, 9, 1), date(2025, 10, 1)),
    ("revenue between 2024 and 2025", date(2024, 1, 1), date(2026, 1, 1)),
])
def test_named_periods_become_exact_ranges(question: str, start: date, end: date) -> None:
    [p] = periods(question)  # the year inside "Q3 2025" is not counted twice
    assert (p.start, p.end) == (start, end)


def test_guidance_says_what_time_means() -> None:
    assert "DATE '2025-01-01'" in time_guidance("How many customers signed up in 2025?")
    assert "not relative to CURRENT_DATE" in time_guidance("How many customers signed up in 2025?")
    assert "not relative" not in time_guidance("Which complete quarter of 2026 had the lowest revenue?")
    assert time_guidance("What is total revenue by product category?") == \
        "The question names no time period: do not filter by date."
    assert time_guidance("What was revenue last month?") == ""
    assert time_guidance("How many customers signed up each year?") == ""


def test_named_year_must_not_become_relative() -> None:
    bad = "SELECT COUNT(*) FROM orders WHERE order_date >= date_trunc('year', CURRENT_DATE) - INTERVAL '1 year'"
    with pytest.raises(ValidationFailed, match="DATE '2025-01-01'"):
        check_periods("How many orders in 2025?", bad, "postgres")
    with pytest.raises(ValidationFailed, match="never mentions it"):
        check_periods("How many orders in 2025?", "SELECT COUNT(*) FROM orders", "postgres")
    check_periods("How many orders in 2025?",
                  "SELECT COUNT(*) FROM orders WHERE order_date >= DATE '2025-01-01' AND order_date < DATE '2026-01-01'", "postgres")
    check_periods("How many orders in 2025?", "SELECT COUNT(*) FROM orders WHERE EXTRACT(YEAR FROM order_date) = 2025", "postgres")
    # Relative wording legitimately needs today's date.
    check_periods("Which complete quarter of 2026 had the lowest revenue?",
                  "SELECT 1 FROM orders WHERE order_date >= DATE '2026-01-01' AND order_date < date_trunc('quarter', CURRENT_DATE)",
                  "postgres")


def test_no_time_in_question_means_no_date_filter() -> None:
    copied = ("SELECT p.category, SUM(oi.quantity) FROM order_items oi JOIN products p ON p.product_id = oi.product_id "
              "JOIN orders o ON o.order_id = oi.order_id WHERE o.order_date >= date_trunc('quarter', CURRENT_DATE) GROUP BY 1")
    with pytest.raises(ValidationFailed, match="no time period"):
        check_periods("What is total revenue by product category?", copied, "postgres")
    with pytest.raises(ValidationFailed, match="no time period"):
        check_periods("Which 5 customers bought most?", "SELECT 1 FROM orders WHERE order_date >= '2025-01-01'", "postgres")
    check_periods("What is total revenue by product category?", "SELECT category, COUNT(*) FROM products GROUP BY 1", "postgres")
    check_periods("What was revenue last month?", "SELECT 1 FROM orders WHERE order_date >= CURRENT_DATE - 30", "postgres")


def test_division_keeps_its_fraction() -> None:
    out = exact_division("SELECT COUNT(*) / COUNT(DISTINCT customer_id) FROM orders", "postgres")
    assert "CAST(COUNT(*) AS DECIMAL)" in out
    assert "AS REAL" in exact_division("SELECT COUNT(*) / COUNT(DISTINCT customer_id) FROM orders", "sqlite")
    for unchanged in ("SELECT SUM(q)::numeric / COUNT(*) FROM t", "SELECT a FROM t", "SELECT INTERVAL '1 day' / 2"):
        assert exact_division(unchanged, "postgres") == unchanged
    assert exact_division("SELECT COUNT(*) / COUNT(*) FROM t", "mysql") == "SELECT COUNT(*) / COUNT(*) FROM t"
    assert exact_division("not sql at all (", "postgres") == "not sql at all ("


def test_division_rewrite_gives_the_exact_answer() -> None:
    import sqlite3
    db = sqlite3.connect(":memory:")
    db.executescript("CREATE TABLE o(c INT); INSERT INTO o VALUES (1),(1),(2),(3),(3),(3),(4);")
    sql = "SELECT COUNT(*) / COUNT(DISTINCT c) FROM o"
    assert db.execute(sql).fetchone()[0] == 1
    assert db.execute(exact_division(sql, "sqlite")).fetchone()[0] == pytest.approx(1.75)


REGION_LAST_YEAR = {"question": "Which region had the highest revenue last year?",
                    "sql": "SELECT c.region, SUM(oi.quantity) AS revenue FROM orders o JOIN customers c ON c.customer_id = o.customer_id "
                           "WHERE o.status = 'completed' AND o.order_date >= date_trunc('year', CURRENT_DATE) - INTERVAL '1 year' "
                           "AND o.order_date < date_trunc('year', CURRENT_DATE) GROUP BY c.region ORDER BY revenue DESC"}
PER_MONTH = {"question": "How many orders were placed per month over the last 12 months?",
             "sql": "SELECT date_trunc('month', o.order_date), COUNT(*) FROM orders o "
                    "WHERE o.order_date >= date_trunc('month', CURRENT_DATE) - INTERVAL '12 months' GROUP BY 1"}
BY_CHANNEL = {"question": "What is the average order value by channel?", "sql": "SELECT o.channel, 1 FROM orders o GROUP BY o.channel"}


def test_an_example_loses_its_period_cleanly() -> None:
    q, sql = without_time(REGION_LAST_YEAR["question"], REGION_LAST_YEAR["sql"], "postgres")
    assert q == "Which region had the highest revenue?"
    assert "CURRENT_DATE" not in sql and "INTERVAL" not in sql and "o.status = 'completed'" in sql and "GROUP BY c.region" in sql
    assert without_time("Revenue in Q3 2025 by channel", "SELECT channel FROM o WHERE d >= DATE '2025-07-01' AND d < DATE '2025-10-01' "
                        "AND status = 'completed'", "postgres") == ("Revenue by channel", "SELECT channel FROM o WHERE status = 'completed'")
    assert without_time(*PER_MONTH.values(), "postgres") is None  # still a monthly breakdown: it would teach the wrong shape
    assert without_time("Revenue last year", "SELECT 1 FROM o WHERE d >= CURRENT_DATE - 1 OR x = 1", "postgres") is None


def test_examples_keep_their_joins_but_never_a_foreign_filter() -> None:
    verified = [REGION_LAST_YEAR, PER_MONTH, BY_CHANNEL]
    [ex] = [v for v in pick_examples(verified, "What is revenue by customer segment?") if "region" in v["sql"]]
    assert ex["question"] == "Which region had the highest revenue?" and "CURRENT_DATE" not in ex["sql"]
    for v in pick_examples(verified, "Which region had the highest revenue in 2026?"):
        assert "CURRENT_DATE" not in v["sql"]
    assert pick_examples(verified, "What was revenue last year by region?")[0] == REGION_LAST_YEAR  # same kind: shown whole
    assert pick_examples(verified, "List the products") == []  # nothing in common
