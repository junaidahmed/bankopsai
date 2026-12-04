"""SQLite storage: investigations, progress events and the audit trail."""
import json
import os
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime

SCHEMA = """
CREATE TABLE IF NOT EXISTS investigations(
  id TEXT PRIMARY KEY, created TEXT, description TEXT, status TEXT, result TEXT);
CREATE TABLE IF NOT EXISTS audit(
  seq INTEGER PRIMARY KEY AUTOINCREMENT, investigation_id TEXT, ts TEXT, action TEXT, detail TEXT);
"""


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class Store:
    def __init__(self, path: str):
        self.path = path
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with self._db() as db:
            db.executescript(SCHEMA)

    @contextmanager
    def _db(self):
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def create(self, description: str) -> str:
        iid = uuid.uuid4().hex[:12]
        with self._db() as db:
            db.execute("INSERT INTO investigations VALUES (?,?,?,?,?)",
                       (iid, now(), description, "running", None))
        return iid

    def audit(self, iid: str, action: str, detail: dict | None = None):
        with self._db() as db:
            db.execute("INSERT INTO audit(investigation_id, ts, action, detail) VALUES (?,?,?,?)",
                       (iid, now(), action, json.dumps(detail or {}, default=str)))

    def finish(self, iid: str, status: str, result: dict | None = None):
        with self._db() as db:
            db.execute("UPDATE investigations SET status=?, result=? WHERE id=?",
                       (status, json.dumps(result) if result else None, iid))

    def transition(self, iid: str, old: str, new: str) -> bool:
        """Atomic status change, so a double click cannot create two tickets."""
        with self._db() as db:
            cur = db.execute("UPDATE investigations SET status=? WHERE id=? AND status=?",
                             (new, iid, old))
            return cur.rowcount == 1

    def get(self, iid: str) -> dict | None:
        with self._db() as db:
            row = db.execute("SELECT * FROM investigations WHERE id=?", (iid,)).fetchone()
            if not row:
                return None
            events = db.execute(
                "SELECT ts, action, detail FROM audit WHERE investigation_id=? ORDER BY seq", (iid,)
            ).fetchall()
        out = dict(row)
        out["result"] = json.loads(out["result"]) if out["result"] else None
        out["audit"] = [{**dict(e), "detail": json.loads(e["detail"])} for e in events]
        return out

    def history(self) -> list[dict]:
        with self._db() as db:
            rows = db.execute(
                "SELECT i.id, i.created, i.description, i.status, "
                "(SELECT a.ts FROM audit a WHERE a.investigation_id = i.id "
                "AND a.action IN ('approved', 'rejected') ORDER BY a.seq DESC LIMIT 1) AS decided "
                "FROM investigations i ORDER BY i.created DESC LIMIT 50").fetchall()
        return [dict(r) for r in rows]
