"""SQLite storage, 3-key deduplication, atomic audit commits, and Places purge."""

import json
from pathlib import Path
import sqlite3

from prospector.models import LeadIn, LeadStatus, PageSpeedResult, ProbeResult, Score, Source

DDL = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;
PRAGMA busy_timeout=5000;

CREATE TABLE IF NOT EXISTS leads (
  id INTEGER PRIMARY KEY,
  source TEXT NOT NULL,
  niche TEXT NOT NULL,
  city TEXT NOT NULL,
  place_id TEXT,
  name TEXT,
  address TEXT,
  phone_raw TEXT,
  phone_e164 TEXT,
  website_url TEXT,
  domain_key TEXT,
  maps_uri TEXT,
  business_status TEXT,
  types_json TEXT NOT NULL DEFAULT '[]',
  rating REAL,
  user_rating_count INTEGER NOT NULL DEFAULT 0,
  category TEXT,
  high_value_boutique INTEGER NOT NULL DEFAULT 0,
  location_count INTEGER NOT NULL DEFAULT 1,
  status TEXT NOT NULL DEFAULT 'PENDING'
    CHECK (status IN ('PENDING','AUDITED','BLOCKED','FILTERED','ERROR','PURGED')),
  exclusion_reason TEXT,
  places_fetched_at TEXT,
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_leads_place ON leads(place_id) WHERE place_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS ux_leads_domain ON leads(domain_key) WHERE domain_key IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS ux_leads_phone ON leads(phone_e164) WHERE phone_e164 IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_leads_batch ON leads(niche, city, status);

CREATE TABLE IF NOT EXISTS audits (
  lead_id INTEGER PRIMARY KEY REFERENCES leads(id) ON DELETE CASCADE,
  outcome TEXT NOT NULL,
  http_status INTEGER,
  final_url TEXT,
  is_https INTEGER NOT NULL DEFAULT 0,
  response_time_ms INTEGER,
  cms TEXT,
  has_whatsapp INTEGER, has_clickable_phone INTEGER, has_email INTEGER,
  has_enquiry_form INTEGER, has_mobile_viewport INTEGER,
  instagram_url TEXT, linkedin_url TEXT, behance_or_houzz_url TEXT,
  mobile_perf_score INTEGER, mobile_seo_score INTEGER, lcp_seconds REAL,
  website_gap INTEGER, business_activity INTEGER, ability_to_pay INTEGER,
  auto_score INTEGER,
  findings_json TEXT NOT NULL DEFAULT '[]',
  error TEXT,
  audited_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS api_usage (
  month TEXT NOT NULL,
  sku TEXT NOT NULL,
  request_count INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (month, sku)
);
"""


def init_db(db_path: Path) -> sqlite3.Connection:
    """Open the SQLite database in WAL mode and ensure the schema exists."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.executescript(DDL)
    return conn


def _find_match(conn: sqlite3.Connection, lead: LeadIn) -> sqlite3.Row | None:
    if lead.place_id:
        row = conn.execute(
            "SELECT * FROM leads WHERE place_id = ?", (lead.place_id,)
        ).fetchone()
        if row is not None:
            return row
    if lead.domain_key:
        row = conn.execute(
            "SELECT * FROM leads WHERE domain_key = ?", (lead.domain_key,)
        ).fetchone()
        if row is not None:
            return row
    if lead.phone_e164:
        row = conn.execute(
            "SELECT * FROM leads WHERE phone_e164 = ?", (lead.phone_e164,)
        ).fetchone()
        if row is not None:
            return row
    return None


def _identity_key_free(
    conn: sqlite3.Connection, column: str, value: str, own_id: int
) -> bool:
    if column not in ("place_id", "domain_key", "phone_e164"):
        raise ValueError(f"Unsupported identity column: {column}")
    row = conn.execute(
        f"SELECT id FROM leads WHERE {column} = ? AND id != ?",
        (value, own_id),
    ).fetchone()
    return row is None


def upsert_lead(
    conn: sqlite3.Connection,
    lead: LeadIn,
    *,
    high_value_boutique: bool = False,
) -> tuple[int, bool]:
    """Insert or deduplicate a lead by place_id -> domain_key -> phone_e164.

    Returns (lead_id, is_duplicate).
    """
    with conn:
        existing = _find_match(conn, lead)
        if existing is None:
            places_fetched_at = "datetime('now')" if lead.source == Source.PLACES else None
            cursor = conn.execute(
                """
                INSERT INTO leads (
                  source, niche, city, place_id, name, address, phone_raw, phone_e164,
                  website_url, domain_key, maps_uri, business_status, types_json,
                  rating, user_rating_count, category, high_value_boutique,
                  places_fetched_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                        CASE WHEN ? = 1 THEN datetime('now') ELSE NULL END)
                """,
                (
                    lead.source.value,
                    lead.niche,
                    lead.city,
                    lead.place_id,
                    lead.name,
                    lead.address,
                    lead.phone_raw,
                    lead.phone_e164,
                    lead.website_url,
                    lead.domain_key,
                    lead.maps_uri,
                    lead.business_status,
                    json.dumps(lead.types),
                    lead.rating,
                    lead.user_rating_count,
                    lead.category,
                    1 if high_value_boutique else 0,
                    1 if places_fetched_at is not None else 0,
                ),
            )
            return int(cursor.lastrowid), False

        lead_id = int(existing["id"])
        is_purged_refresh = (
            existing["status"] == LeadStatus.PURGED.value
            and lead.source == Source.PLACES
        )

        # Increment location_count when a new place_id or phone shares an existing domain.
        shared_domain = (
            lead.domain_key is not None
            and existing["domain_key"] is not None
            and lead.domain_key == existing["domain_key"]
        )
        new_place_on_domain = (
            lead.place_id is not None
            and existing["place_id"] is not None
            and lead.place_id != existing["place_id"]
        )
        new_phone_on_domain = (
            lead.phone_e164 is not None
            and existing["phone_e164"] is not None
            and lead.phone_e164 != existing["phone_e164"]
        )
        location_count = int(existing["location_count"])
        if shared_domain and (new_place_on_domain or new_phone_on_domain):
            location_count += 1

        updates: dict[str, object] = {
            "location_count": location_count,
            "high_value_boutique": 1
            if (bool(existing["high_value_boutique"]) or high_value_boutique)
            else 0,
        }

        # Fill only empty fields; never copy an identity key held by another lead.
        for key, value in (
            ("place_id", lead.place_id),
            ("domain_key", lead.domain_key),
            ("phone_e164", lead.phone_e164),
        ):
            if existing[key] is None and value is not None:
                if _identity_key_free(conn, key, value, lead_id):
                    updates[key] = value

        fillable_text = (
            ("name", lead.name),
            ("address", lead.address),
            ("phone_raw", lead.phone_raw),
            ("website_url", lead.website_url),
            ("maps_uri", lead.maps_uri),
            ("business_status", lead.business_status),
            ("category", lead.category),
        )
        for col, val in fillable_text:
            if not existing[col] and val:
                updates[col] = val

        if existing["rating"] is None and lead.rating is not None:
            updates["rating"] = lead.rating
        if int(existing["user_rating_count"]) == 0 and lead.user_rating_count > 0:
            updates["user_rating_count"] = lead.user_rating_count
        if existing["types_json"] == "[]" and lead.types:
            updates["types_json"] = json.dumps(lead.types)

        set_clauses = [f"{col} = ?" for col in updates]
        params: list[object] = list(updates.values())

        if is_purged_refresh:
            set_clauses.append("status = ?")
            params.append(LeadStatus.PENDING.value)
            set_clauses.append("exclusion_reason = NULL")
            set_clauses.append("places_fetched_at = datetime('now')")
        elif lead.source == Source.PLACES and existing["places_fetched_at"] is None:
            set_clauses.append("places_fetched_at = datetime('now')")

        set_clauses.append("updated_at = datetime('now')")
        params.append(lead_id)

        conn.execute(
            f"UPDATE leads SET {', '.join(set_clauses)} WHERE id = ?",
            params,
        )
        return lead_id, True


def get_pending_leads(
    conn: sqlite3.Connection,
    *,
    niche: str,
    city: str,
    limit: int | None = None,
) -> list[sqlite3.Row]:
    """Fetch PENDING and ERROR leads for a niche + city in insertion order."""
    sql = """
        SELECT * FROM leads
        WHERE niche = ? AND city = ? AND status IN ('PENDING', 'ERROR')
        ORDER BY id ASC
    """
    params: list[object] = [niche, city]
    if limit is not None:
        sql += " LIMIT ?"
        params.append(limit)
    return conn.execute(sql, params).fetchall()


def reset_for_rescore(conn: sqlite3.Connection, *, niche: str, city: str) -> int:
    """Reset non-purged leads for a niche + city back to PENDING for re-auditing."""
    with conn:
        conn.execute(
            """
            DELETE FROM audits
            WHERE lead_id IN (
              SELECT id FROM leads
              WHERE niche = ? AND city = ? AND status != 'PURGED'
            )
            """,
            (niche, city),
        )
        cur = conn.execute(
            """
            UPDATE leads
            SET status = 'PENDING',
                exclusion_reason = NULL,
                updated_at = datetime('now')
            WHERE niche = ? AND city = ? AND status != 'PURGED'
            """,
            (niche, city),
        )
        return cur.rowcount


def save_audit(
    conn: sqlite3.Connection,
    lead_id: int,
    *,
    status: LeadStatus,
    exclusion_reason: str | None = None,
    high_value_boutique: bool | None = None,
    probe: ProbeResult | None = None,
    pagespeed: PageSpeedResult | None = None,
    score: Score | None = None,
    error: str | None = None,
) -> None:
    """Atomically commit a lead's status update and audit row in one transaction."""
    with conn:
        if high_value_boutique is None:
            conn.execute(
                """
                UPDATE leads
                SET status = ?, exclusion_reason = ?, updated_at = datetime('now')
                WHERE id = ?
                """,
                (status.value, exclusion_reason, lead_id),
            )
        else:
            conn.execute(
                """
                UPDATE leads
                SET status = ?, exclusion_reason = ?, high_value_boutique = ?,
                    updated_at = datetime('now')
                WHERE id = ?
                """,
                (
                    status.value,
                    exclusion_reason,
                    1 if high_value_boutique else 0,
                    lead_id,
                ),
            )

        if probe is not None or status in (
            LeadStatus.AUDITED,
            LeadStatus.BLOCKED,
            LeadStatus.ERROR,
        ):
            outcome = probe.outcome.value if probe is not None else "ERROR"
            err_msg = error if error is not None else (probe.error if probe is not None else None)
            conn.execute(
                """
                INSERT INTO audits (
                  lead_id, outcome, http_status, final_url, is_https, response_time_ms,
                  cms, has_whatsapp, has_clickable_phone, has_email, has_enquiry_form,
                  has_mobile_viewport, instagram_url, linkedin_url, behance_or_houzz_url,
                  mobile_perf_score, mobile_seo_score, lcp_seconds,
                  website_gap, business_activity, ability_to_pay, auto_score,
                  findings_json, error, audited_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))
                ON CONFLICT(lead_id) DO UPDATE SET
                  outcome = excluded.outcome,
                  http_status = excluded.http_status,
                  final_url = excluded.final_url,
                  is_https = excluded.is_https,
                  response_time_ms = excluded.response_time_ms,
                  cms = excluded.cms,
                  has_whatsapp = excluded.has_whatsapp,
                  has_clickable_phone = excluded.has_clickable_phone,
                  has_email = excluded.has_email,
                  has_enquiry_form = excluded.has_enquiry_form,
                  has_mobile_viewport = excluded.has_mobile_viewport,
                  instagram_url = excluded.instagram_url,
                  linkedin_url = excluded.linkedin_url,
                  behance_or_houzz_url = excluded.behance_or_houzz_url,
                  mobile_perf_score = excluded.mobile_perf_score,
                  mobile_seo_score = excluded.mobile_seo_score,
                  lcp_seconds = excluded.lcp_seconds,
                  website_gap = excluded.website_gap,
                  business_activity = excluded.business_activity,
                  ability_to_pay = excluded.ability_to_pay,
                  auto_score = excluded.auto_score,
                  findings_json = excluded.findings_json,
                  error = excluded.error,
                  audited_at = datetime('now')
                """,
                (
                    lead_id,
                    outcome,
                    probe.http_status if probe else None,
                    probe.final_url if probe else None,
                    1 if (probe and probe.is_https) else 0,
                    probe.response_time_ms if probe else None,
                    probe.cms.value if probe else None,
                    int(probe.signals.has_whatsapp) if probe else None,
                    int(probe.signals.has_clickable_phone) if probe else None,
                    int(probe.signals.has_email) if probe else None,
                    int(probe.signals.has_enquiry_form) if probe else None,
                    int(probe.signals.has_mobile_viewport) if probe else None,
                    probe.signals.instagram_url if probe else None,
                    probe.signals.linkedin_url if probe else None,
                    probe.signals.behance_or_houzz_url if probe else None,
                    pagespeed.mobile_perf_score if pagespeed else None,
                    pagespeed.mobile_seo_score if pagespeed else None,
                    pagespeed.lcp_seconds if pagespeed else None,
                    score.website_gap if score else None,
                    score.business_activity if score else None,
                    score.ability_to_pay if score else None,
                    score.auto_score if score else None,
                    json.dumps(score.findings if score else []),
                    err_msg,
                ),
            )


def purge_expired_places(conn: sqlite3.Connection, *, retention_days: int) -> int:
    """Null stored Places content older than retention_days while keeping place_id."""
    modifier = f"-{retention_days} days"
    with conn:
        rows = conn.execute(
            """
            SELECT id FROM leads
            WHERE source = 'places'
              AND status != 'PURGED'
              AND places_fetched_at IS NOT NULL
              AND places_fetched_at < datetime('now', ?)
            """,
            (modifier,),
        ).fetchall()
        if not rows:
            return 0
        lead_ids = [(int(r["id"]),) for r in rows]
        conn.executemany(
            """
            UPDATE leads
            SET name = NULL,
                address = NULL,
                phone_raw = NULL,
                phone_e164 = NULL,
                website_url = NULL,
                domain_key = NULL,
                maps_uri = NULL,
                business_status = NULL,
                types_json = '[]',
                rating = NULL,
                user_rating_count = 0,
                category = NULL,
                status = 'PURGED',
                exclusion_reason = NULL,
                updated_at = datetime('now')
            WHERE id = ?
            """,
            lead_ids,
        )
        conn.executemany(
            """
            UPDATE audits
            SET final_url = NULL,
                instagram_url = NULL,
                linkedin_url = NULL,
                behance_or_houzz_url = NULL
            WHERE lead_id = ?
            """,
            lead_ids,
        )
        return len(lead_ids)


def get_leads_for_export(
    conn: sqlite3.Connection, *, niche: str, city: str
) -> list[sqlite3.Row]:
    """Return all stored leads and joined audit data for niche + city."""
    return conn.execute(
        """
        SELECT l.*,
               a.outcome, a.http_status, a.final_url, a.is_https, a.response_time_ms,
               a.cms, a.has_whatsapp, a.has_clickable_phone, a.has_email,
               a.has_enquiry_form, a.has_mobile_viewport,
               a.instagram_url, a.linkedin_url, a.behance_or_houzz_url,
               a.mobile_perf_score, a.mobile_seo_score, a.lcp_seconds,
               a.website_gap, a.business_activity, a.ability_to_pay,
               a.auto_score, a.findings_json, a.error AS audit_error, a.audited_at
        FROM leads l
        LEFT JOIN audits a ON a.lead_id = l.id
        WHERE l.niche = ? AND l.city = ?
        ORDER BY l.id ASC
        """,
        (niche, city),
    ).fetchall()
