"""Monthly API quota accounting with reserve-before-send semantics."""

from datetime import datetime, timezone
import sqlite3

TEXT_SEARCH_ENTERPRISE_SKU = "text_search_enterprise"


def current_month_utc(now: datetime | None = None) -> str:
    """Return YYYY-MM in UTC."""
    ts = now if now is not None else datetime.now(timezone.utc)
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    else:
        ts = ts.astimezone(timezone.utc)
    return ts.strftime("%Y-%m")


def get_usage(
    conn: sqlite3.Connection,
    *,
    sku: str = TEXT_SEARCH_ENTERPRISE_SKU,
    month: str | None = None,
) -> int:
    """Return the recorded API call count for the given month and SKU."""
    month_key = month or current_month_utc()
    row = conn.execute(
        "SELECT request_count FROM api_usage WHERE month = ? AND sku = ?",
        (month_key, sku),
    ).fetchone()
    return int(row["request_count"]) if row is not None else 0


def reserve_quota(
    conn: sqlite3.Connection,
    *,
    limit: int,
    sku: str = TEXT_SEARCH_ENTERPRISE_SKU,
    month: str | None = None,
) -> bool:
    """Atomically reserve one API call in a BEGIN IMMEDIATE transaction.

    Returns True if reserved, False if the monthly cap has been reached.
    """
    month_key = month or current_month_utc()
    if conn.in_transaction:
        conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(
            "INSERT OR IGNORE INTO api_usage (month, sku, request_count) VALUES (?, ?, 0)",
            (month_key, sku),
        )
        row = conn.execute(
            "SELECT request_count FROM api_usage WHERE month = ? AND sku = ?",
            (month_key, sku),
        ).fetchone()
        current = int(row["request_count"]) if row is not None else 0
        if current >= limit:
            conn.rollback()
            return False
        conn.execute(
            """
            UPDATE api_usage
            SET request_count = request_count + 1
            WHERE month = ? AND sku = ?
            """,
            (month_key, sku),
        )
        conn.commit()
        return True
    except Exception:
        if conn.in_transaction:
            conn.rollback()
        raise
