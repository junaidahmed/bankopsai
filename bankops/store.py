"""SQLite storage: investigations, progress events and the audit trail."""
import hashlib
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
CREATE TABLE IF NOT EXISTS input_blobs(digest TEXT PRIMARY KEY, payload TEXT);
CREATE TABLE IF NOT EXISTS run_inputs(investigation_id TEXT PRIMARY KEY, digest TEXT);
"""


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class Store:
    def __init__(self, path: str):
        self.path = path
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with self._db() as db:
            db.executescript(SCHEMA)
        self._merge_old_inputs()
        self._import_input_files()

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

    def create_imported(self, description: str, issue: dict) -> str:
        """A ticket created in Jira. It waits in 'inbox' until a person starts or dismisses it."""
        iid = uuid.uuid4().hex[:12]
        with self._db() as db:
            db.execute("INSERT INTO investigations VALUES (?,?,?,?,?)",
                       (iid, now(), description, "inbox", None))
        self.audit(iid, "imported", issue)
        return iid

    def save_input(self, iid: str, description: str, text: str, name: str, events: list):
        """Keep what was investigated, so a failed run or an earlier upload can run again.
        The content is stored once, whatever the number of investigations that used it."""
        payload = json.dumps({"description": description, "text": text, "name": name,
                              "events": events}, sort_keys=True)
        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:20]
        with self._db() as db:
            db.execute("INSERT OR IGNORE INTO input_blobs(digest, payload) VALUES (?, ?)",
                       (digest, payload))
            db.execute("INSERT OR REPLACE INTO run_inputs(investigation_id, digest) "
                       "VALUES (?, ?)", (iid, digest))

    def input_ids(self) -> set[str]:
        with self._db() as db:
            return {r[0] for r in db.execute("SELECT investigation_id FROM run_inputs")}

    def seen_lines(self, name: str) -> list[str]:
        """Lines of this file that earlier investigations already used."""
        with self._db() as db:
            payloads = [r[0] for r in db.execute(
                "SELECT payload FROM input_blobs WHERE digest IN (SELECT digest FROM run_inputs)")]
        lines: set[str] = set()
        for payload in payloads:
            data = json.loads(payload)
            if data.get("name") == name:
                lines.update(line for line in data["text"].splitlines() if line.strip())
        return sorted(lines)

    def has_input(self, iid: str) -> bool:
        return iid in self.input_ids()

    def load_input(self, iid: str) -> dict | None:
        with self._db() as db:
            row = db.execute(
                "SELECT b.payload FROM run_inputs r JOIN input_blobs b ON b.digest = r.digest "
                "WHERE r.investigation_id = ?", (iid,)).fetchone()
        return json.loads(row[0]) if row else None

    def _merge_old_inputs(self):
        """An earlier version kept one full copy per investigation (run_inputs.payload).
        Fold those copies into the shared table so repeats are stored once."""
        with self._db() as db:
            columns = [c[1] for c in db.execute("PRAGMA table_info(run_inputs)")]
            if "payload" not in columns:
                return
            rows = db.execute("SELECT investigation_id, payload FROM run_inputs").fetchall()
            db.execute("DROP TABLE run_inputs")
            db.execute("CREATE TABLE run_inputs(investigation_id TEXT PRIMARY KEY, digest TEXT)")
        for iid, payload in rows:
            data = json.loads(payload)
            self.save_input(iid, data["description"], data["text"], data["name"],
                            data.get("events", []))

    def _import_input_files(self):
        """Move inputs that an earlier version kept as files (db/inputs) into the database."""
        folder = os.path.join(os.path.dirname(self.path) or ".", "inputs")
        if not os.path.isdir(folder):
            return
        for entry in os.listdir(folder):
            path = os.path.join(folder, entry)
            if not entry.endswith(".json"):
                continue
            try:
                with open(path, encoding="utf-8") as f:
                    data = json.load(f)
                self.save_input(entry[:-5], data["description"], data["text"], data["name"],
                                data.get("events", []))
                os.remove(path)
            except (OSError, ValueError, KeyError):
                continue
        try:
            os.rmdir(folder)  # only succeeds when it is empty
        except OSError:
            pass

    def known_issue_keys(self) -> set[str]:
        """Jira keys already imported, or created or commented on by this app."""
        with self._db() as db:
            imported = db.execute("SELECT detail FROM audit WHERE action='imported'").fetchall()
        keys = {json.loads(r["detail"]).get("key") for r in imported}
        return {k for k in keys | {r.get("jira_key") for r in self.history()} if k}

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
                "SELECT i.id, i.created, i.description, i.status, i.result, "
                "(SELECT a.ts FROM audit a WHERE a.investigation_id = i.id "
                "AND a.action IN ('approved', 'rejected') ORDER BY a.seq DESC LIMIT 1) AS decided, "
                "(SELECT a.detail FROM audit a WHERE a.investigation_id = i.id "
                "AND a.action = 'imported' LIMIT 1) AS imported, "
                "(SELECT a.detail FROM audit a WHERE a.investigation_id = i.id "
                "AND a.action = 'run_failed' ORDER BY a.seq DESC LIMIT 1) AS failure, "
                "(SELECT a.detail FROM audit a WHERE a.investigation_id = i.id "
                "AND a.action = 'submitted' ORDER BY a.seq LIMIT 1) AS submitted "
                "FROM investigations i ORDER BY i.created DESC LIMIT 50").fetchall()
        out = []
        for r in rows:
            row = dict(r)
            imported = json.loads(row.pop("imported")) if row["imported"] else {}
            row["imported_key"] = imported.get("key")
            submitted = json.loads(row.pop("submitted")) if row["submitted"] else {}
            row["file"] = submitted.get("file")
            row["digest"] = submitted.get("digest")
            row["preview"] = submitted.get("preview") or {}
            row["records"] = submitted.get("records")
            row["source"] = submitted.get("source", "upload" if submitted else None)
            failure = json.loads(row["failure"]) if row["failure"] else {}
            row["failure"] = failure.get("error") if row["status"] == "failed" else None
            row["failure_kind"] = failure.get("kind") if row["status"] == "failed" else None
            result = json.loads(row.pop("result")) if row["result"] else None
            report = result["report"] if result else None
            hypotheses = report["hypotheses"] if report else []
            row.update(
                severity=report["severity"] if report else None,
                top_cause=hypotheses[0]["cause"] if hypotheses else None,
                seconds=result["metrics"]["seconds"] if result else None,
                tokens=result["metrics"]["tokens"] if result else None,
                jira_key=result.get("jira_key") if result else None)
            out.append(row)
        return out
