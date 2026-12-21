"""SQLite storage: runs, sources, findings and Discord deliveries.

On GitHub the database file is restored from, and saved back to, the
`state` branch around each run (see .github/workflows/research.yml).
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scoring.scoring import RankedFinding

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    mode TEXT NOT NULL,
    dry_run INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'running',
    search_credits INTEGER NOT NULL DEFAULT 0,
    claude_calls INTEGER NOT NULL DEFAULT 0,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    notes TEXT
);
CREATE TABLE IF NOT EXISTS sources (
    id INTEGER PRIMARY KEY,
    normalised_url TEXT NOT NULL UNIQUE,
    url TEXT NOT NULL,
    title TEXT,
    domain TEXT,
    published_at TEXT,
    extraction TEXT,
    first_seen_run INTEGER REFERENCES runs(id)
);
CREATE TABLE IF NOT EXISTS findings (
    id INTEGER PRIMARY KEY,
    run_id INTEGER NOT NULL REFERENCES runs(id),
    topic TEXT NOT NULL,
    rank INTEGER,
    headline TEXT NOT NULL,
    category TEXT NOT NULL,
    summary TEXT,
    why_it_matters TEXT,
    published_date TEXT,
    event_date TEXT,
    organisations TEXT,
    key_facts TEXT,
    confidence TEXT,
    single_source INTEGER,
    speculative INTEGER,
    opinion INTEGER,
    score_total REAL,
    score_components TEXT,
    created_at TEXT NOT NULL,
    delivered_at TEXT
);
CREATE TABLE IF NOT EXISTS finding_sources (
    finding_id INTEGER NOT NULL REFERENCES findings(id),
    source_id INTEGER NOT NULL REFERENCES sources(id),
    PRIMARY KEY (finding_id, source_id)
);
CREATE TABLE IF NOT EXISTS deliveries (
    id INTEGER PRIMARY KEY,
    report_key TEXT NOT NULL,
    part INTEGER NOT NULL,
    topic TEXT NOT NULL,
    run_id INTEGER REFERENCES runs(id),
    status TEXT NOT NULL,
    discord_message_id TEXT,
    posted_at TEXT NOT NULL,
    UNIQUE (report_key, part)
);
CREATE TABLE IF NOT EXISTS feedback (
    id INTEGER PRIMARY KEY,
    finding_id INTEGER REFERENCES findings(id),
    rating INTEGER,
    note TEXT,
    created_at TEXT NOT NULL
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Database:
    def __init__(self, path: str | Path) -> None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    # ----------------------------------------------------------------- runs

    def start_run(self, mode: str, dry_run: bool) -> int:
        cur = self.conn.execute(
            "INSERT INTO runs (started_at, mode, dry_run) VALUES (?, ?, ?)", (_now(), mode, int(dry_run))
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def finish_run(self, run_id: int, *, status: str, search_credits: int, claude_calls: int,
                   input_tokens: int, output_tokens: int, notes: str = "") -> None:
        self.conn.execute(
            """UPDATE runs SET finished_at=?, status=?, search_credits=?, claude_calls=?,
               input_tokens=?, output_tokens=?, notes=? WHERE id=?""",
            (_now(), status, search_credits, claude_calls, input_tokens, output_tokens, notes, run_id),
        )
        self.conn.commit()

    # -------------------------------------------------------------- repeats

    def reported_urls(self, topic: str) -> set[str]:
        """Normalised URLs of sources behind findings already posted for this topic."""
        rows = self.conn.execute(
            """SELECT DISTINCT s.normalised_url FROM sources s
               JOIN finding_sources fs ON fs.source_id = s.id
               JOIN findings f ON f.id = fs.finding_id
               WHERE f.topic = ? AND f.delivered_at IS NOT NULL""",
            (topic,),
        )
        return {r[0] for r in rows}

    def reported_headlines(self, topic: str, days: int) -> list[str]:
        since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
        rows = self.conn.execute(
            "SELECT headline FROM findings WHERE topic = ? AND delivered_at IS NOT NULL AND delivered_at >= ?",
            (topic, since),
        )
        return [r[0] for r in rows]

    # ------------------------------------------------------------- findings

    def save_findings(self, run_id: int, topic: str, findings: list[RankedFinding]) -> list[int]:
        ids: list[int] = []
        with self.conn:
            for f in findings:
                d = f.draft
                cur = self.conn.execute(
                    """INSERT INTO findings (run_id, topic, rank, headline, category, summary, why_it_matters,
                       published_date, event_date, organisations, key_facts, confidence, single_source,
                       speculative, opinion, score_total, score_components, created_at)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (run_id, topic, f.rank, d.headline, d.category, d.summary, d.why_it_matters,
                     d.published_date, d.event_date, json.dumps(d.organisations), json.dumps(d.key_facts),
                     f.confidence, int(f.single_source), int(d.speculative), int(d.opinion),
                     f.total, json.dumps(f.components), _now()),
                )
                finding_id = int(cur.lastrowid)
                for s in f.sources:
                    self.conn.execute(
                        """INSERT INTO sources (normalised_url, url, title, domain, published_at, extraction, first_seen_run)
                           VALUES (?,?,?,?,?,?,?) ON CONFLICT(normalised_url) DO NOTHING""",
                        (s.normalised_url, s.url, s.title, s.domain,
                         s.published.isoformat() if s.published else None, s.extraction, run_id),
                    )
                    source_id = self.conn.execute(
                        "SELECT id FROM sources WHERE normalised_url = ?", (s.normalised_url,)
                    ).fetchone()[0]
                    self.conn.execute(
                        "INSERT OR IGNORE INTO finding_sources (finding_id, source_id) VALUES (?, ?)",
                        (finding_id, source_id),
                    )
                ids.append(finding_id)
        return ids

    def mark_delivered(self, finding_ids: list[int]) -> None:
        with self.conn:
            self.conn.executemany(
                "UPDATE findings SET delivered_at = ? WHERE id = ?", [(_now(), i) for i in finding_ids]
            )

    # ----------------------------------------------------------- deliveries

    def part_delivered(self, report_key: str, part: int) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM deliveries WHERE report_key = ? AND part = ? AND status = 'posted'", (report_key, part)
        ).fetchone()
        return row is not None

    def record_delivery(self, report_key: str, part: int, topic: str, run_id: int,
                        status: str, message_id: str | None) -> None:
        with self.conn:
            self.conn.execute(
                """INSERT INTO deliveries (report_key, part, topic, run_id, status, discord_message_id, posted_at)
                   VALUES (?,?,?,?,?,?,?)
                   ON CONFLICT(report_key, part) DO UPDATE SET
                     status=excluded.status, discord_message_id=excluded.discord_message_id,
                     posted_at=excluded.posted_at, run_id=excluded.run_id""",
                (report_key, part, topic, run_id, status, message_id, _now()),
            )
