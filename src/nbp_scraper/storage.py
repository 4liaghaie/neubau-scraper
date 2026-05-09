from __future__ import annotations

import json
import os
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

TRACKING_QUERY_PARAMS = {
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "gclid",
    "fbclid",
    "mc_cid",
    "mc_eid",
}


@dataclass
class ListingState:
    url: str
    first_seen_ts: int
    last_seen_ts: int
    last_hash: Optional[str]
    last_published_date: Optional[str]
    last_scraped_ts: Optional[int]
    status: Optional[str]


class StateStore:
    def __init__(self, db_path: Path) -> None:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path
        self.conn = self._connect(db_path)
        self.conn.row_factory = sqlite3.Row
        try:
            self._init_schema()
        except sqlite3.OperationalError as exc:
            if "disk i/o error" not in str(exc).lower():
                raise
            recovered_path = self._recover_corrupt_db(db_path)
            self.db_path = recovered_path
            self.conn = self._connect(recovered_path)
            self.conn.row_factory = sqlite3.Row
            self._init_schema()

    @staticmethod
    def _connect(db_path: Path) -> sqlite3.Connection:
        conn = sqlite3.connect(str(db_path))
        conn.execute("PRAGMA journal_mode=MEMORY")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn

    def _recover_corrupt_db(self, db_path: Path) -> Path:
        try:
            self.conn.close()
        except Exception:
            pass

        ts = int(time.time())
        corrupt_copy = db_path.with_name(f"{db_path.stem}.corrupt.{ts}{db_path.suffix}")
        fallback_db = db_path.with_name(f"{db_path.stem}.recovered.{ts}{db_path.suffix}")
        journal = Path(str(db_path) + "-journal")

        try:
            if db_path.exists():
                os.replace(str(db_path), str(corrupt_copy))
            if journal.exists():
                journal.unlink(missing_ok=True)
            return db_path
        except OSError:
            return fallback_db

    def close(self) -> None:
        self.conn.close()

    def _init_schema(self) -> None:
        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS listings (
                url TEXT PRIMARY KEY,
                first_seen_ts INTEGER,
                last_seen_ts INTEGER,
                last_hash TEXT,
                last_published_date TEXT,
                last_scraped_ts INTEGER,
                status TEXT
            )
            """
        )
        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS runs (
                run_id TEXT PRIMARY KEY,
                started_ts INTEGER,
                finished_ts INTEGER,
                mode TEXT,
                seed TEXT,
                pages INTEGER,
                urls_found INTEGER,
                "new" INTEGER,
                updated INTEGER,
                unchanged INTEGER,
                failed INTEGER
            )
            """
        )
        self.conn.commit()

    @staticmethod
    def canonicalize_url(url: str) -> str:
        parts = urlsplit(url)
        path = parts.path or "/"
        if path != "/" and path.endswith("/"):
            path = path.rstrip("/")

        keep_pairs: list[tuple[str, str]] = []
        for key, value in parse_qsl(parts.query, keep_blank_values=True):
            lk = key.lower()
            if lk in TRACKING_QUERY_PARAMS or lk.startswith("utm_"):
                continue
            keep_pairs.append((key, value))

        keep_pairs.sort(key=lambda kv: (kv[0], kv[1]))
        query = urlencode(keep_pairs, doseq=True)
        return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, query, ""))

    def upsert_run_start(self, run_id: str, mode: str, seed: str, started_ts: int) -> None:
        self.conn.execute(
            """
            INSERT INTO runs(run_id, started_ts, finished_ts, mode, seed, pages, urls_found, "new", updated, unchanged, failed)
            VALUES(?, ?, NULL, ?, ?, 0, 0, 0, 0, 0, 0)
            ON CONFLICT(run_id) DO UPDATE SET
              started_ts=excluded.started_ts,
              mode=excluded.mode,
              seed=excluded.seed
            """,
            (run_id, started_ts, mode, seed),
        )
        self.conn.commit()

    def finalize_run(self, run_id: str, summary: dict[str, Any], finished_ts: int) -> None:
        self.conn.execute(
            """
            UPDATE runs
            SET finished_ts=?, pages=?, urls_found=?, "new"=?, updated=?, unchanged=?, failed=?
            WHERE run_id=?
            """,
            (
                finished_ts,
                int(summary.get("pages", 0)),
                int(summary.get("urls_found", 0)),
                int(summary.get("new", 0)),
                int(summary.get("updated", 0)),
                int(summary.get("unchanged", 0)),
                int(summary.get("failed", 0)),
                run_id,
            ),
        )
        self.conn.commit()

    def get_listing(self, canonical_url: str) -> Optional[ListingState]:
        row = self.conn.execute(
            "SELECT * FROM listings WHERE url=?",
            (canonical_url,),
        ).fetchone()
        if not row:
            return None
        return ListingState(
            url=row["url"],
            first_seen_ts=row["first_seen_ts"],
            last_seen_ts=row["last_seen_ts"],
            last_hash=row["last_hash"],
            last_published_date=row["last_published_date"],
            last_scraped_ts=row["last_scraped_ts"],
            status=row["status"],
        )

    def upsert_listing(
        self,
        canonical_url: str,
        content_hash: Optional[str],
        published_date: Optional[str],
        status: str,
        now_ts: Optional[int] = None,
    ) -> None:
        ts = now_ts or int(time.time())
        self.conn.execute(
            """
            INSERT INTO listings(url, first_seen_ts, last_seen_ts, last_hash, last_published_date, last_scraped_ts, status)
            VALUES(?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(url) DO UPDATE SET
              last_seen_ts=excluded.last_seen_ts,
              last_hash=COALESCE(excluded.last_hash, listings.last_hash),
              last_published_date=COALESCE(excluded.last_published_date, listings.last_published_date),
              last_scraped_ts=excluded.last_scraped_ts,
              status=excluded.status
            """,
            (canonical_url, ts, ts, content_hash, published_date, ts, status),
        )
        self.conn.commit()

    def touch_seen(self, canonical_url: str, now_ts: Optional[int] = None) -> None:
        ts = now_ts or int(time.time())
        self.conn.execute(
            "UPDATE listings SET last_seen_ts=? WHERE url=?",
            (ts, canonical_url),
        )
        self.conn.commit()

    def max_published_date(self) -> Optional[str]:
        row = self.conn.execute("SELECT MAX(last_published_date) AS max_date FROM listings").fetchone()
        if not row:
            return None
        return row["max_date"]

    def sample_for_revalidation(self, rate: float, max_count: int) -> list[str]:
        if max_count <= 0:
            return []
        pct = max(0.0, min(1.0, rate)) * 100
        rows = self.conn.execute(
            """
            SELECT url FROM listings
            WHERE abs(random()) % 10000 < ? * 100
            LIMIT ?
            """,
            (pct, max_count),
        ).fetchall()
        return [str(row["url"]) for row in rows]

    @staticmethod
    def stable_content_hash(item: dict[str, Any]) -> str:
        payload = dict(item)
        payload.pop("scraped_at_unix", None)
        payload.pop("run_id", None)
        payload.pop("scraped_at", None)
        serialized = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        import hashlib

        return hashlib.sha256(serialized.encode("utf-8")).hexdigest()
