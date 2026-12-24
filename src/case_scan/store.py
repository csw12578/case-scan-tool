"""SQLite 状态库：脱敏结论、事务日志和可恢复状态。"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from .util import now_text


JSON_COLUMNS = {"details_json", "pages_json", "raw_rotations_json", "target_rotations_json", "summary_json"}


SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL,
    summary_json TEXT
);
CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    original_rel TEXT NOT NULL,
    original_name TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    size INTEGER NOT NULL,
    mtime_ns INTEGER NOT NULL,
    status TEXT NOT NULL,
    analysis_key TEXT,
    page_count INTEGER,
    raw_rotations_json TEXT,
    target_rotations_json TEXT,
    target_name TEXT,
    category TEXT,
    reason_code TEXT,
    message TEXT,
    details_json TEXT,
    pages_json TEXT,
    number_prefix TEXT,
    number_year TEXT,
    number_serial TEXT,
    final_rel TEXT,
    final_sha256 TEXT,
    quarantine_rel TEXT,
    txid TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_documents_run ON documents(run_id);
CREATE TABLE IF NOT EXISTS journal (
    txid TEXT PRIMARY KEY,
    doc_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    source_rel TEXT NOT NULL,
    backup_rel TEXT,
    staged_rel TEXT,
    target_rel TEXT NOT NULL,
    original_sha TEXT NOT NULL,
    expected_final_sha TEXT NOT NULL,
    state TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


class Store:
    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        con = sqlite3.connect(str(self.db_path), timeout=15.0)
        con.row_factory = sqlite3.Row
        try:
            con.execute("PRAGMA foreign_keys=ON")
            con.execute("PRAGMA busy_timeout=15000")
            yield con
            con.commit()
        except BaseException:
            con.rollback()
            raise
        finally:
            con.close()

    def _init(self) -> None:
        with self.connect() as con:
            con.execute("PRAGMA journal_mode=WAL")
            con.execute("PRAGMA synchronous=FULL")
            con.executescript(SCHEMA)

    @staticmethod
    def _encode(fields: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for key, value in fields.items():
            if key in JSON_COLUMNS and value is not None and not isinstance(value, str):
                out[key] = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
            else:
                out[key] = value
        return out

    @staticmethod
    def decode_doc(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
        doc = dict(row)
        for key in ("details_json", "pages_json", "raw_rotations_json", "target_rotations_json"):
            raw = doc.get(key)
            if isinstance(raw, str):
                try:
                    doc[key[:-5]] = json.loads(raw)
                except ValueError:
                    doc[key[:-5]] = None
            elif raw is None:
                doc[key[:-5]] = None
        return doc

    def create_run(self, run_id: str) -> None:
        with self.connect() as con:
            con.execute(
                "INSERT INTO runs(id,started_at,status) VALUES(?,?,?)",
                (run_id, now_text(), "running"),
            )

    def get_open_run(self) -> dict[str, Any] | None:
        with self.connect() as con:
            row = con.execute(
                "SELECT * FROM runs WHERE status IN ('running','paused') ORDER BY started_at DESC LIMIT 1"
            ).fetchone()
            if row is None:
                return None
            data = dict(row)
            if data.get("summary_json"):
                try:
                    data["summary"] = json.loads(data["summary_json"])
                except ValueError:
                    pass
            return data

    def find_known_final(self, final_rel: str, final_sha: str) -> dict[str, Any] | None:
        with self.connect() as con:
            row = con.execute(
                "SELECT * FROM documents WHERE status IN ('completed','skipped_known') "
                "AND final_rel=? AND final_sha256=? ORDER BY id DESC LIMIT 1",
                (final_rel, final_sha),
            ).fetchone()
            return self.decode_doc(row) if row else None

    def finish_run(self, run_id: str, status: str, summary: dict[str, Any]) -> None:
        with self.connect() as con:
            con.execute(
                "UPDATE runs SET status=?,finished_at=?,summary_json=? WHERE id=?",
                (status, now_text(), json.dumps(summary, ensure_ascii=False), run_id),
            )

    def set_run_summary(self, run_id: str, summary: dict[str, Any]) -> None:
        with self.connect() as con:
            con.execute(
                "UPDATE runs SET summary_json=? WHERE id=?",
                (json.dumps(summary, ensure_ascii=False), run_id),
            )

    def find_known_kept(self, original_rel: str, sha256: str) -> dict[str, Any] | None:
        with self.connect() as con:
            row = con.execute(
                "SELECT * FROM documents WHERE status='resolved_kept' "
                "AND original_rel=? AND sha256=? ORDER BY id DESC LIMIT 1",
                (original_rel, sha256),
            ).fetchone()
            return self.decode_doc(row) if row else None

    def list_active_quarantined(self) -> list[dict[str, Any]]:
        with self.connect() as con:
            rows = con.execute(
                "SELECT d.* FROM documents d JOIN ("
                "SELECT quarantine_rel, MAX(id) AS mid FROM documents "
                "WHERE status='quarantined' AND quarantine_rel IS NOT NULL "
                "GROUP BY quarantine_rel"
                ") latest ON d.id=latest.mid ORDER BY d.id"
            ).fetchall()
            return [self.decode_doc(row) for row in rows]

    def update_quarantine_group(self, quarantine_rel: str, **fields: Any) -> None:
        if not fields:
            return
        data = self._encode(fields)
        data["updated_at"] = now_text()
        assignments = ",".join(f"{key}=?" for key in data)
        with self.connect() as con:
            con.execute(
                f"UPDATE documents SET {assignments} WHERE quarantine_rel=? AND status='quarantined'",
                (*data.values(), quarantine_rel),
            )

    def insert_doc(self, run_id: str, **fields: Any) -> int:
        now = now_text()
        data = self._encode(fields)
        data.update({"run_id": run_id, "created_at": now, "updated_at": now})
        keys = ",".join(data)
        marks = ",".join("?" for _ in data)
        with self.connect() as con:
            cur = con.execute(f"INSERT INTO documents({keys}) VALUES({marks})", tuple(data.values()))
            return int(cur.lastrowid)

    def update_doc(self, doc_id: int, **fields: Any) -> None:
        if not fields:
            return
        data = self._encode(fields)
        data["updated_at"] = now_text()
        assignments = ",".join(f"{key}=?" for key in data)
        with self.connect() as con:
            con.execute(f"UPDATE documents SET {assignments} WHERE id=?", (*data.values(), doc_id))

    def get_doc(self, doc_id: int) -> dict[str, Any] | None:
        with self.connect() as con:
            row = con.execute("SELECT * FROM documents WHERE id=?", (doc_id,)).fetchone()
            return self.decode_doc(row) if row else None

    def list_docs(self, run_id: str) -> list[dict[str, Any]]:
        with self.connect() as con:
            rows = con.execute("SELECT * FROM documents WHERE run_id=? ORDER BY id", (run_id,)).fetchall()
            return [self.decode_doc(row) for row in rows]

    def create_journal(self, **fields: Any) -> None:
        now = now_text()
        data = dict(fields)
        data.setdefault("state", "started")
        data.update({"created_at": now, "updated_at": now})
        keys = ",".join(data)
        marks = ",".join("?" for _ in data)
        with self.connect() as con:
            con.execute(f"INSERT INTO journal({keys}) VALUES({marks})", tuple(data.values()))

    def update_journal(self, txid: str, state: str) -> None:
        with self.connect() as con:
            con.execute("UPDATE journal SET state=?,updated_at=? WHERE txid=?", (state, now_text(), txid))

    def get_journal(self, txid: str) -> dict[str, Any] | None:
        with self.connect() as con:
            row = con.execute("SELECT * FROM journal WHERE txid=?", (txid,)).fetchone()
            return dict(row) if row else None

    def list_unfinished_journals(self) -> list[dict[str, Any]]:
        with self.connect() as con:
            rows = con.execute(
                "SELECT * FROM journal WHERE state NOT IN ('completed','rolled_back') ORDER BY created_at"
            ).fetchall()
            return [dict(row) for row in rows]

    def latest_run(self) -> dict[str, Any] | None:
        with self.connect() as con:
            row = con.execute("SELECT * FROM runs ORDER BY started_at DESC LIMIT 1").fetchone()
            if row is None:
                return None
            data = dict(row)
            if data.get("summary_json"):
                try:
                    data["summary"] = json.loads(data["summary_json"])
                except ValueError:
                    pass
            return data
