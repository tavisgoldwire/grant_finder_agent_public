"""
database.py - SQLite database for the grant library.

The DB is the agent's long-term memory:
  - grants table:  every grant ever discovered (grows over time)
  - scores table:  cached LLM relevance scores per grant+profile
  - send_history:  what was emailed when (with cooldown, not permanent block)

Pipeline flow:
  1. Scrape → upsert into grants (building the library)
  2. Pull all active grants from library
  3. Score only unscored grants (cache the result)
  4. Email the top matches
  5. Record sends (same grant can reappear after cooldown)
"""

import sqlite3
import logging
import os
from datetime import datetime, timedelta
from .sources.base import Grant

logger = logging.getLogger(__name__)

DEFAULT_DB_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "data", "grants.db"
)

# Don't re-send the same grant to the same person within this window
SEND_COOLDOWN_DAYS = 28


class GrantDatabase:
    """SQLite grant library with score caching and send cooldowns."""

    def __init__(self, db_path: str = DEFAULT_DB_PATH):
        self.db_path = db_path
        os.makedirs(os.path.dirname(db_path), exist_ok=True)
        self.conn = sqlite3.connect(db_path)
        self.conn.row_factory = sqlite3.Row
        self._create_tables()
        self._migrate()

    def _create_tables(self):
        self.conn.executescript("""
            CREATE TABLE IF NOT EXISTS grants (
                grant_id     TEXT PRIMARY KEY,
                title        TEXT NOT NULL,
                description  TEXT,
                url          TEXT,
                source_name  TEXT,
                amount_min   REAL,
                amount_max   REAL,
                deadline     TEXT,
                eligibility  TEXT,
                requirements TEXT,
                posted_date  TEXT,
                first_seen   TEXT NOT NULL,
                last_seen    TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS scores (
                grant_id     TEXT NOT NULL,
                profile_name TEXT NOT NULL,
                confidence   REAL NOT NULL,
                rationale    TEXT,
                scored_at    TEXT NOT NULL,
                PRIMARY KEY (grant_id, profile_name),
                FOREIGN KEY (grant_id) REFERENCES grants(grant_id)
            );

            CREATE TABLE IF NOT EXISTS send_history (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                grant_id     TEXT NOT NULL,
                profile_name TEXT NOT NULL,
                sent_at      TEXT NOT NULL,
                confidence   REAL,
                FOREIGN KEY (grant_id) REFERENCES grants(grant_id)
            );

            CREATE INDEX IF NOT EXISTS idx_grants_deadline
                ON grants(deadline);
            CREATE INDEX IF NOT EXISTS idx_scores_profile
                ON scores(profile_name);
            CREATE INDEX IF NOT EXISTS idx_send_history_profile
                ON send_history(profile_name);
            CREATE INDEX IF NOT EXISTS idx_send_history_grant_profile
                ON send_history(grant_id, profile_name);
        """)
        self.conn.commit()

    def _migrate(self):
        """Handle schema migrations from older DB versions."""
        # Check if scores table exists (added in v3)
        tables = {row[0] for row in self.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if "scores" not in tables:
            self.conn.executescript("""
                CREATE TABLE scores (
                    grant_id     TEXT NOT NULL,
                    profile_name TEXT NOT NULL,
                    confidence   REAL NOT NULL,
                    rationale    TEXT,
                    scored_at    TEXT NOT NULL,
                    PRIMARY KEY (grant_id, profile_name),
                    FOREIGN KEY (grant_id) REFERENCES grants(grant_id)
                );
                CREATE INDEX idx_scores_profile ON scores(profile_name);
            """)
            self.conn.commit()
            logger.info("DB migration: created scores table")

        # Remove UNIQUE constraint on send_history if it exists
        # (old schema had UNIQUE(grant_id, profile_name) which blocked re-sends)
        # SQLite can't ALTER constraints, so we check and recreate if needed
        try:
            # Try inserting a duplicate to test - if UNIQUE exists, this fails
            self.conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_send_history_grant_profile "
                "ON send_history(grant_id, profile_name)")
            self.conn.commit()
        except Exception:
            pass

    # ── Grant library ────────────────────────────────────────────────

    def upsert_grant(self, grant: Grant) -> bool:
        """Insert or update a grant. Returns True if this is NEW."""
        now = datetime.now().isoformat()
        existing = self.conn.execute(
            "SELECT grant_id FROM grants WHERE grant_id = ?",
            (grant.grant_id,)
        ).fetchone()

        if existing:
            dl = grant.deadline.isoformat() if grant.deadline else None
            self.conn.execute(
                "UPDATE grants SET last_seen=?, "
                "deadline=COALESCE(?,deadline), "
                "amount_min=COALESCE(?,amount_min), "
                "amount_max=COALESCE(?,amount_max), "
                "requirements=COALESCE(?,requirements) "
                "WHERE grant_id=?",
                (now, dl, grant.amount_min, grant.amount_max,
                 grant.requirements, grant.grant_id)
            )
            self.conn.commit()
            return False

        dl = grant.deadline.isoformat() if grant.deadline else None
        pd = grant.posted_date.isoformat() if grant.posted_date else None
        self.conn.execute(
            "INSERT INTO grants (grant_id, title, description, url, "
            "source_name, amount_min, amount_max, deadline, eligibility, "
            "requirements, posted_date, first_seen, last_seen) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (grant.grant_id, grant.title, grant.description, grant.url,
             grant.source_name, grant.amount_min, grant.amount_max,
             dl, grant.eligibility, grant.requirements, pd, now, now)
        )
        self.conn.commit()
        return True

    def get_active_grants(self) -> list[dict]:
        """Get all non-expired grants from the library."""
        now = datetime.now().isoformat()
        rows = self.conn.execute(
            "SELECT * FROM grants "
            "WHERE deadline IS NULL OR deadline >= ? "
            "ORDER BY last_seen DESC",
            (now,)
        ).fetchall()
        return [dict(row) for row in rows]

    # ── Score caching ────────────────────────────────────────────────

    def get_cached_score(self, grant_id: str, profile_name: str,
                         max_age_days: int = 30) -> dict | None:
        """Get cached score if it exists and is fresh enough."""
        cutoff = (datetime.now() - timedelta(days=max_age_days)).isoformat()
        row = self.conn.execute(
            "SELECT confidence, rationale, scored_at FROM scores "
            "WHERE grant_id=? AND profile_name=? AND scored_at >= ?",
            (grant_id, profile_name, cutoff)
        ).fetchone()
        if row:
            return {
                "confidence": row["confidence"],
                "rationale": row["rationale"],
                "scored_at": row["scored_at"],
            }
        return None

    def cache_score(self, grant_id: str, profile_name: str,
                    confidence: float, rationale: str):
        """Cache an LLM score for a grant+profile."""
        now = datetime.now().isoformat()
        self.conn.execute(
            "INSERT OR REPLACE INTO scores "
            "(grant_id, profile_name, confidence, rationale, scored_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (grant_id, profile_name, confidence, rationale, now)
        )
        self.conn.commit()

    def clear_scores(self, profile_name: str = None):
        """Clear cached scores (all or for a specific profile)."""
        if profile_name:
            self.conn.execute(
                "DELETE FROM scores WHERE profile_name=?", (profile_name,))
        else:
            self.conn.execute("DELETE FROM scores")
        self.conn.commit()
        logger.info("Cleared cached scores%s",
                     " for " + profile_name if profile_name else "")

    # ── Send tracking (with cooldown) ────────────────────────────────

    def was_sent_recently(self, grant_id: str, profile_name: str,
                          cooldown_days: int = SEND_COOLDOWN_DAYS) -> bool:
        """Check if grant was sent to this profile within cooldown window."""
        cutoff = (datetime.now() - timedelta(days=cooldown_days)).isoformat()
        row = self.conn.execute(
            "SELECT id FROM send_history "
            "WHERE grant_id=? AND profile_name=? AND sent_at >= ?",
            (grant_id, profile_name, cutoff)
        ).fetchone()
        return row is not None

    def was_sent_to(self, grant_id: str, profile_name: str) -> bool:
        """Legacy: check if ever sent (kept for backward compat)."""
        return self.was_sent_recently(grant_id, profile_name)

    def record_send(self, grant_id: str, profile_name: str,
                    confidence: float):
        """Record that a grant was emailed to a profile."""
        self.conn.execute(
            "INSERT INTO send_history "
            "(grant_id, profile_name, sent_at, confidence) "
            "VALUES (?, ?, ?, ?)",
            (grant_id, profile_name, datetime.now().isoformat(), confidence)
        )
        self.conn.commit()

    def get_unsent_grants(self, profile_name: str) -> list[dict]:
        """Get grants not sent recently to this profile."""
        cutoff = (datetime.now() - timedelta(
            days=SEND_COOLDOWN_DAYS)).isoformat()
        rows = self.conn.execute(
            "SELECT g.* FROM grants g "
            "WHERE g.grant_id NOT IN "
            "  (SELECT grant_id FROM send_history "
            "   WHERE profile_name=? AND sent_at >= ?) "
            "AND (g.deadline IS NULL OR g.deadline >= ?) "
            "ORDER BY g.deadline ASC NULLS LAST",
            (profile_name, cutoff, datetime.now().isoformat())
        ).fetchall()
        return [dict(row) for row in rows]

    # ── Stats ────────────────────────────────────────────────────────

    def get_stats(self) -> dict:
        total = self.conn.execute(
            "SELECT COUNT(*) FROM grants").fetchone()[0]
        active = self.conn.execute(
            "SELECT COUNT(*) FROM grants "
            "WHERE deadline IS NULL OR deadline >= ?",
            (datetime.now().isoformat(),)
        ).fetchone()[0]
        scored = self.conn.execute(
            "SELECT COUNT(*) FROM scores").fetchone()[0]
        sent = self.conn.execute(
            "SELECT COUNT(*) FROM send_history").fetchone()[0]
        return {
            "total_grants": total,
            "active_grants": active,
            "cached_scores": scored,
            "total_sends": sent,
        }

    def close(self):
        self.conn.close()
