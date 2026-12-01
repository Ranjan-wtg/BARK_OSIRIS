"""SQLite storage for back-office input (US1, US2).

Each course has a *draft* (what the coordinator is working on) and a *published*
version (what students and the OOAPI endpoint see). Submitting copies the draft to
published. Every save and submit is kept in a history table, so changes can be
reviewed and compared over time.

SQLite is a single local file: no external database service, nothing to host.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

# Schema migrations, applied in order. PRAGMA user_version records how many have run,
# so upgrading the application never needs a manual database step and never drops data.
# Only ever append to this list; never edit a migration that has shipped.
MIGRATIONS: list[str] = [
    # 1: initial schema (IF NOT EXISTS so databases from before versioning upgrade cleanly)
    """
    CREATE TABLE IF NOT EXISTS course_input (
        course_code     TEXT PRIMARY KEY,
        draft           TEXT NOT NULL,
        draft_by        TEXT NOT NULL,
        draft_at        TEXT NOT NULL,
        published       TEXT,
        published_by    TEXT,
        published_at    TEXT
    );
    CREATE TABLE IF NOT EXISTS course_input_history (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        course_code     TEXT NOT NULL,
        action          TEXT NOT NULL CHECK (action IN ('save', 'submit')),
        data            TEXT NOT NULL,
        by_user         TEXT NOT NULL,
        at              TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS ix_history_code ON course_input_history(course_code, id);
    """,
    # 2: audit log for security-relevant events (sign-in, refused access, data reloads)
    """
    CREATE TABLE audit_log (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        at          TEXT NOT NULL,
        event       TEXT NOT NULL,
        username    TEXT,
        ip          TEXT,
        detail      TEXT
    );
    CREATE INDEX ix_audit_at ON audit_log(at);
    """,
]


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


@dataclass
class CourseInput:
    course_code: str
    draft: dict
    draft_by: str
    draft_at: str
    published: dict | None
    published_by: str | None
    published_at: str | None

    @property
    def status(self) -> str:
        if self.published is None:
            return "draft"
        if self.published != self.draft:
            return "changes pending"
        return "published"


@dataclass
class HistoryEntry:
    id: int
    course_code: str
    action: str
    data: dict
    by_user: str
    at: str


class Store:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        if str(self.path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self._memory = None
        if str(self.path) == ":memory:":
            self._memory = sqlite3.connect(":memory:", check_same_thread=False)
        self.migrate()

    def migrate(self) -> int:
        """Apply pending migrations; returns the schema version afterwards."""
        with self._conn() as c:
            if self._memory is None:
                c.execute("PRAGMA journal_mode=WAL")  # readers don't block the writer
            version = c.execute("PRAGMA user_version").fetchone()[0]
            if version > len(MIGRATIONS):
                raise RuntimeError(f"Database schema version {version} is newer than this application "
                                   f"({len(MIGRATIONS)}). Upgrade the application.")
            for n, sql in enumerate(MIGRATIONS[version:], start=version + 1):
                c.executescript("BEGIN;" + sql + f"PRAGMA user_version = {n}; COMMIT;")
            return c.execute("PRAGMA user_version").fetchone()[0]

    def backup(self, target: Path | str) -> Path:
        """Consistent online copy of the database (safe while the app is running)."""
        target = Path(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as src:
            dst = sqlite3.connect(target)
            try:
                src.backup(dst)
            finally:
                dst.close()
        return target

    def audit(self, event: str, username: str | None = None, ip: str | None = None, detail: str = "") -> None:
        with self._conn() as c:
            c.execute("INSERT INTO audit_log (at, event, username, ip, detail) VALUES (?, ?, ?, ?, ?)",
                      (now_iso(), event, username, ip, detail[:1000]))

    def audit_entries(self, limit: int = 200) -> list[dict]:
        with self._conn() as c:
            rows = c.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    def counts(self) -> dict:
        with self._conn() as c:
            return {"inputs": c.execute("SELECT COUNT(*) FROM course_input").fetchone()[0],
                    "published": c.execute("SELECT COUNT(*) FROM course_input WHERE published IS NOT NULL").fetchone()[0]}

    @contextmanager
    def _conn(self):
        conn = self._memory or sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            if self._memory is None:
                conn.close()

    @staticmethod
    def _row(r: sqlite3.Row) -> CourseInput:
        return CourseInput(
            r["course_code"], json.loads(r["draft"]), r["draft_by"], r["draft_at"],
            json.loads(r["published"]) if r["published"] else None, r["published_by"], r["published_at"],
        )

    def get(self, code: str) -> CourseInput | None:
        with self._conn() as c:
            r = c.execute("SELECT * FROM course_input WHERE course_code = ?", (code,)).fetchone()
        return self._row(r) if r else None

    def all(self) -> dict[str, CourseInput]:
        with self._conn() as c:
            rows = c.execute("SELECT * FROM course_input").fetchall()
        return {r["course_code"]: self._row(r) for r in rows}

    def save_draft(self, code: str, data: dict, user: str) -> CourseInput:
        at = now_iso()
        blob = json.dumps(data, ensure_ascii=False, sort_keys=True)
        with self._conn() as c:
            c.execute(
                """INSERT INTO course_input (course_code, draft, draft_by, draft_at) VALUES (?, ?, ?, ?)
                   ON CONFLICT(course_code) DO UPDATE SET draft = excluded.draft,
                   draft_by = excluded.draft_by, draft_at = excluded.draft_at""",
                (code, blob, user, at),
            )
            c.execute("INSERT INTO course_input_history (course_code, action, data, by_user, at) VALUES (?, 'save', ?, ?, ?)",
                      (code, blob, user, at))
        return self.get(code)  # type: ignore[return-value]

    def submit(self, code: str, data: dict, user: str) -> CourseInput:
        """Save the draft and publish it in one transaction."""
        at = now_iso()
        blob = json.dumps(data, ensure_ascii=False, sort_keys=True)
        with self._conn() as c:
            c.execute(
                """INSERT INTO course_input (course_code, draft, draft_by, draft_at, published, published_by, published_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(course_code) DO UPDATE SET draft = excluded.draft, draft_by = excluded.draft_by,
                   draft_at = excluded.draft_at, published = excluded.published,
                   published_by = excluded.published_by, published_at = excluded.published_at""",
                (code, blob, user, at, blob, user, at),
            )
            c.execute("INSERT INTO course_input_history (course_code, action, data, by_user, at) VALUES (?, 'submit', ?, ?, ?)",
                      (code, blob, user, at))
        return self.get(code)  # type: ignore[return-value]

    def history(self, code: str) -> list[HistoryEntry]:
        with self._conn() as c:
            rows = c.execute("SELECT * FROM course_input_history WHERE course_code = ? ORDER BY id DESC", (code,)).fetchall()
        return [HistoryEntry(r["id"], r["course_code"], r["action"], json.loads(r["data"]), r["by_user"], r["at"]) for r in rows]
