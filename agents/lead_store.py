"""
Lead Store
A lightweight local CRM: tracks every lead you discover, de-duplicates
against leads you've already seen, and holds outreach drafts until you
approve them for sending. Backed by SQLite (one file, zero setup).

Statuses a lead moves through:
    new -> drafted -> approved -> sent -> replied / won / lost
"""
import sqlite3
import logging
from datetime import datetime, timedelta
from difflib import SequenceMatcher
from typing import Dict, List, Optional

logger = logging.getLogger("LeadStore")

DB_PATH = "leads.db"


def find_similar_in(title: str, company: str, candidates: List[Dict],
                     threshold: float = 0.82) -> Optional[Dict]:
    """Pure fuzzy-duplicate check against an in-memory list of leads — no
    DB access, so a batch of N new leads can fetch candidates once and
    check all N against the same list instead of running N queries."""
    title_norm = title.lower().strip()
    for row in candidates:
        existing_title = (row.get("title") or "").lower().strip()
        if not existing_title:
            continue
        ratio = SequenceMatcher(None, title_norm, existing_title).ratio()
        # Require both title similarity AND matching company (when both
        # have one) to avoid false positives on generic titles like
        # "Python Developer Needed" that legitimately recur.
        same_company = (
            not company or not row.get("company")
            or company.lower().strip() == (row.get("company") or "").lower().strip()
        )
        if ratio >= threshold and same_company:
            return row
    return None


SCHEMA = """
CREATE TABLE IF NOT EXISTS leads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,           -- e.g. freelancer, upwork, fiverr, web
    source_url TEXT,                -- link to the original project/job post
    dedupe_key TEXT UNIQUE,         -- source_url or email, used to prevent duplicates
    client_name TEXT,
    company TEXT,
    contact_email TEXT,
    title TEXT,
    snippet TEXT,
    status TEXT DEFAULT 'new',
    draft_subject TEXT,
    draft_body TEXT,
    score INTEGER DEFAULT 0,        -- relevance score computed at discovery time
    budget TEXT,                    -- extracted budget/rate text, if any
    crm_id TEXT,                    -- id of the matching record in your external CRM, if synced
    followed_up_at TEXT,            -- timestamp of last automated follow-up, if any
    loss_reason TEXT,                -- why a lead was marked lost, if applicable
    created_at TEXT,
    updated_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_leads_status_created ON leads(status, created_at);
"""


class LeadStore:
    def __init__(self, db_path: str = DB_PATH):
        self.db_path = db_path
        self._init_db()

    def _connect(self):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self):
        with self._connect() as conn:
            conn.executescript(SCHEMA)

    # ---------------- Dedup + create ----------------
    def exists(self, dedupe_key: str) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM leads WHERE dedupe_key = ?", (dedupe_key,)
            ).fetchone()
            return row is not None

    def add_lead(self, source: str, dedupe_key: str, client_name: str = "",
                 company: str = "", contact_email: str = "", title: str = "",
                 snippet: str = "", source_url: str = "", score: int = 0,
                 budget: str = "") -> Optional[int]:
        """Returns the new lead id, or None if this lead already exists (skipped)."""
        if self.exists(dedupe_key):
            logger.info(f"Skipping duplicate lead: {dedupe_key}")
            return None
        now = datetime.utcnow().isoformat()
        with self._connect() as conn:
            cur = conn.execute(
                """INSERT INTO leads
                   (source, source_url, dedupe_key, client_name, company,
                    contact_email, title, snippet, status, score, budget,
                    created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'new', ?, ?, ?, ?)""",
                (source, source_url, dedupe_key, client_name, company,
                 contact_email, title, snippet, score, budget, now, now),
            )
            logger.info(f"New lead #{cur.lastrowid}: {client_name or company} ({source})")
            return cur.lastrowid

    # ---------------- Draft / approval workflow ----------------
    def save_draft(self, lead_id: int, subject: str, body: str):
        self._update(lead_id, status="drafted", draft_subject=subject, draft_body=body)

    def approve(self, lead_id: int):
        self._update(lead_id, status="approved")

    def mark_sent(self, lead_id: int):
        self._update(lead_id, status="sent")

    def mark_status(self, lead_id: int, status: str):
        self._update(lead_id, status=status)

    def set_crm_id(self, lead_id: int, crm_id: str):
        self._update(lead_id, crm_id=crm_id)

    def mark_replied(self, lead_id: int):
        self._update(lead_id, status="replied")

    def mark_followed_up(self, lead_id: int):
        self._update(lead_id, followed_up_at=datetime.utcnow().isoformat())

    def mark_won(self, lead_id: int):
        self._update(lead_id, status="won")

    def mark_lost(self, lead_id: int, reason: str = ""):
        self._update(lead_id, status="lost", loss_reason=reason)

    def active_recent_leads(self, days: int = 30) -> List[Dict]:
        cutoff = (datetime.utcnow() - timedelta(days=days)).isoformat()
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM leads WHERE status != 'lost' AND created_at > ?", (cutoff,)
            ).fetchall()
            return [dict(r) for r in rows]

    def find_similar(self, title: str, company: str, threshold: float = 0.82) -> Optional[Dict]:
        """Single-lookup fuzzy duplicate check. A discover() batch should
        call active_recent_leads() once and reuse find_similar_in()
        against the in-memory list instead, to avoid one query per
        candidate lead."""
        return find_similar_in(title, company, self.active_recent_leads(), threshold)

    def list_stale_sent(self, days: int = 3) -> List[Dict]:
        """Leads that were sent (or last followed up) more than `days` ago,
        have a real contact email, and haven't replied yet — candidates for
        an automated follow-up."""
        cutoff = (datetime.utcnow() - timedelta(days=days)).isoformat()
        with self._connect() as conn:
            rows = conn.execute(
                """SELECT * FROM leads
                   WHERE status = 'sent'
                     AND contact_email != ''
                     AND COALESCE(followed_up_at, updated_at) < ?
                   ORDER BY created_at""",
                (cutoff,),
            ).fetchall()
            return [dict(r) for r in rows]

    def _update(self, lead_id: int, **fields):
        fields["updated_at"] = datetime.utcnow().isoformat()
        set_clause = ", ".join(f"{k} = ?" for k in fields)
        with self._connect() as conn:
            conn.execute(
                f"UPDATE leads SET {set_clause} WHERE id = ?",
                (*fields.values(), lead_id),
            )

    # ---------------- Queries ----------------
    def get(self, lead_id: int) -> Optional[Dict]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
            return dict(row) if row else None

    def list_by_status(self, status: str) -> List[Dict]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM leads WHERE status = ? ORDER BY created_at", (status,)
            ).fetchall()
            return [dict(r) for r in rows]

    def all_leads(self) -> List[Dict]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM leads ORDER BY created_at DESC").fetchall()
            return [dict(r) for r in rows]

    def counts_by_status(self) -> Dict[str, int]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT status, COUNT(*) as n FROM leads GROUP BY status"
            ).fetchall()
            return {r["status"]: r["n"] for r in rows}

    def counts_by_source(self) -> Dict[str, int]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT source, COUNT(*) as n FROM leads GROUP BY source ORDER BY n DESC"
            ).fetchall()
            return {r["source"]: r["n"] for r in rows}

    def top_scored(self, limit: int = 10) -> List[Dict]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM leads WHERE status != 'lost' ORDER BY score DESC, created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    def win_rate_by_source(self) -> Dict[str, Dict[str, int]]:
        """For each source: how many leads were sent, how many of those
        were won or lost, so you can see which boards actually convert
        instead of just which ones produce the most volume."""
        with self._connect() as conn:
            rows = conn.execute(
                """SELECT source, status, COUNT(*) as n FROM leads
                   WHERE status IN ('sent', 'replied', 'won', 'lost')
                   GROUP BY source, status"""
            ).fetchall()
        result: Dict[str, Dict[str, int]] = {}
        for row in rows:
            result.setdefault(row["source"], {"sent": 0, "replied": 0, "won": 0, "lost": 0})
            result[row["source"]][row["status"]] = row["n"]
        return result
