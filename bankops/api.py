"""FastAPI backend. The only place that writes to Jira, and only after approval."""
import hashlib
import json
import logging
import secrets
import threading
import time

from typing import Literal
from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, UploadFile
from pydantic import BaseModel, Field

from .assistant import reply as assistant_reply
from .config import Settings
from .integrations import default_closing, make_jira, make_sentry
from .masking import mask, mask_obj
from .orchestrator import investigate
from .store import Store

ALLOWED = (".log", ".txt", ".json", ".csv")
logging.basicConfig(level=logging.INFO, format="%(message)s")


class Dismissal(BaseModel):
    reason: str = Field(min_length=3, max_length=500)
    update_jira: bool = False  # the UI ticks this by default; the API never closes unasked
    status: str | None = Field(default=None, max_length=60)  # which closing status to use


class Decision(BaseModel):
    approve: bool
    existing_issue_key: str | None = None


class Turn(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(max_length=2000)


class Question(BaseModel):
    question: str = Field(min_length=2, max_length=500)
    history: list[Turn] = Field(default_factory=list, max_length=8)


def create_app(settings: Settings | None = None, *, background: bool = True) -> FastAPI:
    s = settings or Settings()
    if not s.api_key:
        raise RuntimeError("Set BANKOPS_API_KEY before starting the API")
    store = Store(s.db_path)
    jira = make_jira(s)

    def auth(x_api_key: str = Header(default="")):
        if not secrets.compare_digest(x_api_key.encode(), s.api_key.encode()):
            raise HTTPException(401, "Missing or invalid API key")

    app = FastAPI(title="BankOpsAI", dependencies=[Depends(auth)],
                  docs_url=None, redoc_url=None, openapi_url=None)

    def read_log(logs: UploadFile) -> tuple[str, bytes, str]:
        name = (logs.filename or "").lower()
        if not name.endswith(ALLOWED):
            raise HTTPException(415, f"Allowed file types: {', '.join(ALLOWED)}")
        raw = logs.file.read(s.max_upload_bytes + 1)
        if len(raw) > s.max_upload_bytes:
            raise HTTPException(413, "File is larger than 10 MB")
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise HTTPException(400, "File is not valid UTF-8 text") from exc
        if not text.strip() or "\x00" in text:
            raise HTTPException(400, "File is empty or binary")
        return name, raw, text

    def read_preview(raw: str) -> dict:
        """The first picked record (time, level, message), kept so lists can show what it was."""
        try:
            data = json.loads(raw) if raw else {}
        except ValueError:
            data = {}
        return {k: mask(str(data.get(k, "")))[:300] for k in ("time", "level", "message")
                if isinstance(data, dict) and data.get(k)}

    def fingerprint(text: str) -> dict:
        """Tells two uploads of the same file apart when different records were picked."""
        return {"digest": hashlib.sha1(text.encode("utf-8")).hexdigest()[:10],
                "records": sum(1 for line in text.splitlines() if line.strip())}

    def explain_failure(exc: Exception) -> tuple[str, str]:
        """'service' = the model or network failed, so trying again can help.
        'analysis' = the agents ran but the result was rejected."""
        raw = mask(str(exc))
        low = raw.lower()
        if any(w in low for w in ("401", "403", "api key", "api_key", "token_invalidated",
                                  "unauthorized", "authentication", "permission denied")):
            return "service", ("The model key was rejected. Put a valid key in .env, restart "
                               "the API, then re-investigate. (" + raw[:160] + ")")
        if any(w in low for w in ("429", "503", "unavailable", "timeout", "timed out",
                                  "connection", "rate limit", "quota")):
            return "service", ("The model service is busy or unreachable. Try again in a "
                               "minute. (" + raw[:160] + ")")
        return "analysis", raw[:500]

    def run(iid: str, description: str, text: str, filename: str, sentry_events: list):
        def progress(action, detail=None):
            store.audit(iid, action, detail)

        try:
            result = investigate(description, text, filename, settings=s,
                                 sentry=make_sentry(s, sentry_events), jira=jira,
                                 on_progress=progress)
            store.audit(iid, "run_completed", result["metrics"] | {"steps": None})
            store.finish(iid, "awaiting_approval", result)
        except Exception as exc:
            kind, message = explain_failure(exc)
            store.audit(iid, "run_failed", {"error": message, "kind": kind})
            store.finish(iid, "failed")

    @app.get("/health")
    def health():
        return {"status": "ok", "llm": s.llm_provider, "sentry": s.sentry_mode,
                "jira": s.jira_mode}

    sync_lock = threading.Lock()

    def sync_jira() -> int:
        """Import tickets that people created in Jira since the last check."""
        with sync_lock:
            known = store.known_issue_keys()
            imported = 0
            for issue in jira.new_issues(s.jira_import_days):
                if issue["key"] in known:
                    continue
                text = f"{issue['summary']}\n\n{issue['description']}".strip()
                store.create_imported(mask(text)[:4000], mask_obj(
                    {k: issue.get(k) for k in ("key", "summary", "reporter", "created",
                                               "status", "priority", "url")}))
                imported += 1
            return imported

    def poll_jira():
        while True:
            try:
                sync_jira()
            except Exception as exc:  # Jira may be down; try again next round
                logging.getLogger("bankops").warning("Jira check failed: %s", mask(str(exc)))
            time.sleep(s.jira_sync_seconds)

    if background and s.jira_sync_seconds > 0:
        threading.Thread(target=poll_jira, daemon=True).start()

    @app.post("/jira/sync")
    def jira_sync():
        try:
            return {"imported": sync_jira()}
        except Exception as exc:
            raise HTTPException(502, "Jira check failed") from exc

    jira_cache = {"keys": [], "at": 0.0, "data": {}}  # Jira is asked at most every 10 s

    @app.get("/jira/status")
    def jira_status():
        """Live Jira status and assignee for every ticket this app created."""
        keys = sorted({r["jira_key"] for r in store.history() if r.get("jira_key")})
        if jira_cache["keys"] != keys or time.monotonic() - jira_cache["at"] > 10:
            try:
                data = jira.status(keys)
            except Exception as exc:
                raise HTTPException(502, "Jira status is unavailable") from exc
            jira_cache.update(keys=keys, at=time.monotonic(), data=data)
        return jira_cache["data"]

    @app.post("/investigations", status_code=202)
    def submit(description: str = Form(min_length=5, max_length=4000),
               source: str = Form(default="upload", pattern="^(upload|sample)$"),
               preview: str = Form(default="", max_length=1500),
               logs: UploadFile = File(),
               sentry_file: UploadFile | None = File(default=None)):
        name, raw, text = read_log(logs)
        events = []
        if sentry_file is not None and s.sentry_mode != "real":  # demo events for the mock
            try:
                events = json.loads(sentry_file.file.read(1_000_000))
                assert all(isinstance(e, dict) and "id" in e for e in events)
            except Exception as exc:
                raise HTTPException(400, "Sentry file must be a JSON list of events") from exc
        iid = store.create(mask(description))
        store.audit(iid, "submitted", {"file": mask(name), "bytes": len(raw), "source": source,
                                       "preview": read_preview(preview), **fingerprint(text)})
        store.save_input(iid, description, mask(text), mask(name), events)
        args = (iid, description, text, name, events)
        if background:
            threading.Thread(target=run, args=args, daemon=True).start()
        else:
            run(*args)
        return {"id": iid}

    @app.get("/investigations")
    def history():
        kept = store.input_ids()
        return [dict(r, has_input=r["id"] in kept) for r in store.history()]

    @app.get("/uploads/seen")
    def seen(file: str):
        """Lines of an uploaded file that were already investigated."""
        return {"lines": store.seen_lines(mask(file))}

    @app.post("/investigations/{iid}/again", status_code=202)
    def again(iid: str):
        """Run an earlier upload again as a new investigation, with the same description and log."""
        item = get(iid)
        saved = store.load_input(iid)
        if saved is None:
            raise HTTPException(409, "The original log was not kept. Upload it again.")
        new = store.create(mask(saved["description"]))
        store.audit(new, "submitted", {"file": mask(saved["name"]), "bytes": len(saved["text"]),
                                       "source": "upload", "again_of": item["id"],
                                       "preview": next((e["detail"].get("preview", {})
                                                        for e in item["audit"]
                                                        if e["action"] == "submitted"), {}),
                                       **fingerprint(saved["text"])})
        store.save_input(new, saved["description"], saved["text"], saved["name"],
                         saved["events"])
        args = (new, saved["description"], saved["text"], saved["name"], saved["events"])
        if background:
            threading.Thread(target=run, args=args, daemon=True).start()
        else:
            run(*args)
        return {"id": new}

    def imported_key(iid: str) -> str | None:
        item = store.get(iid)
        for e in (item or {}).get("audit", []):
            if e["action"] == "imported":
                return (e["detail"] or {}).get("key")
        return None

    @app.get("/investigations/{iid}")
    def get(iid: str):
        item = store.get(iid)
        if not item:
            raise HTTPException(404, "Not found")
        return item

    @app.post("/investigations/{iid}/start", status_code=202)
    def start(iid: str, logs: UploadFile | None = File(default=None)):
        """Investigate a ticket imported from Jira, with or without an extra log file."""
        item = get(iid)
        if item["status"] != "inbox":
            raise HTTPException(409, f"Investigation is '{item['status']}', not in the inbox")
        name, text = "jira-ticket.txt", item["description"]
        if logs is not None and logs.filename:
            name, _, text = read_log(logs)
        if not store.transition(iid, "inbox", "running"):
            raise HTTPException(409, "Investigation was already started")
        store.audit(iid, "submitted", {"file": mask(name), "bytes": len(text),
                                       **fingerprint(text)})
        store.save_input(iid, item["description"], mask(text), mask(name), [])
        args = (iid, item["description"], text, name, [])
        if background:
            threading.Thread(target=run, args=args, daemon=True).start()
        else:
            run(*args)
        return {"id": iid}

    @app.post("/investigations/{iid}/retry", status_code=202)
    def retry(iid: str, logs: UploadFile | None = File(default=None)):
        """Run a failed investigation again, with the same input or a new log file."""
        item = get(iid)
        if item["status"] != "failed":
            raise HTTPException(409, f"Investigation is '{item['status']}', not failed")
        saved = store.load_input(iid)
        if logs is not None and logs.filename:
            name, _, text = read_log(logs)
            saved = {"description": item["description"], "text": text, "name": name,
                     "events": (saved or {}).get("events", [])}
        elif saved is None and imported_key(iid):  # runs from before inputs were kept
            saved = {"description": item["description"], "text": item["description"],
                     "name": "jira-ticket.txt", "events": []}
        if saved is None:
            raise HTTPException(409, "The original log was not kept. Submit the incident again.")
        if not store.transition(iid, "failed", "running"):
            raise HTTPException(409, "Investigation was already restarted")
        attempt = 2 + sum(e["action"] == "retried" for e in item["audit"])
        store.audit(iid, "retried", {"attempt": attempt, "file": mask(saved["name"])})
        store.save_input(iid, saved["description"], mask(saved["text"]), saved["name"],
                         saved["events"])
        args = (iid, saved["description"], saved["text"], saved["name"], saved["events"])
        if background:
            threading.Thread(target=run, args=args, daemon=True).start()
        else:
            run(*args)
        return {"id": iid}

    @app.post("/investigations/{iid}/dismiss")
    def dismiss(iid: str, dismissal: Dismissal):
        item = get(iid)
        if not (store.transition(iid, "inbox", "dismissed")
                or (imported_key(iid) and store.transition(iid, "failed", "dismissed"))):
            raise HTTPException(409, f"A '{item['status']}' investigation cannot be dismissed")
        reason = mask(dismissal.reason.strip())
        store.audit(iid, "dismissed", {"reason": reason})
        outcome = {"updated": False, "commented": False, "status": None, "error": ""}
        if dismissal.update_jira:
            key = imported_key(iid)
            try:
                if not key:
                    raise ValueError("This investigation has no Jira ticket")
                options = jira.closing_options(key)
                wanted = (dismissal.status or "").lower()
                chosen = next((o for o in options if o["status"].lower() == wanted),
                              None) or default_closing(options)
                # Comment first, so Jira always shows why, even if the status change fails.
                jira.comment(key, f"Dismissed in BankOpsAI: not an incident. Reason: {reason}")
                outcome["commented"] = True
                if chosen is None:
                    raise ValueError("Comment added, but this ticket has no closing status")
                outcome["status"] = jira.move(key, chosen["id"])
                outcome["updated"] = True
            except Exception as exc:  # Jira trouble must never undo the local dismiss
                outcome["error"] = str(exc) or exc.__class__.__name__
            store.audit(iid, "jira_updated", {"key": key, **outcome})
        return {"status": "dismissed", "jira": outcome}

    @app.get("/investigations/{iid}/jira/options")
    def jira_options(iid: str):
        """Closing statuses Jira offers for this imported ticket, and the suggested one."""
        get(iid)
        key = imported_key(iid)
        if not key:
            return {"key": None, "options": [], "default": None, "error": ""}
        try:
            options = jira.closing_options(key)
        except Exception as exc:
            return {"key": key, "options": [], "default": None, "error": str(exc)}
        best = default_closing(options)
        return {"key": key, "options": [o["status"] for o in options],
                "default": best["status"] if best else None, "error": ""}

    @app.post("/investigations/{iid}/decision")
    def decide(iid: str, decision: Decision):
        item = get(iid)
        if not store.transition(iid, "awaiting_approval", "deciding"):
            raise HTTPException(409, f"Investigation is '{item['status']}', not awaiting approval")
        result = item["result"]
        if not decision.approve:
            store.audit(iid, "rejected")
            store.finish(iid, "rejected", result)
            return {"status": "rejected"}
        draft = result["jira"]
        # Only a key the user typed is used; a model-suggested key is never acted on.
        key = (decision.existing_issue_key or "").strip().upper()
        body = mask(draft["description"])
        store.audit(iid, "approved", {"existing_issue_key": key or None})
        try:
            if key:
                if not key.replace("-", "").isalnum():
                    raise ValueError("Invalid issue key")
                key = jira.comment(key, body)
            else:
                key = jira.create(mask(draft["summary"]), body, draft["severity"])
        except Exception as exc:
            store.audit(iid, "external_error", {"system": "jira", "error": mask(str(exc))[:300]})
            store.finish(iid, "awaiting_approval", result)
            raise HTTPException(502, "Jira write failed; you can retry") from exc
        store.audit(iid, "external_call", {"system": "jira", "op": "write", "key": key})
        result["jira_key"] = key
        store.finish(iid, "ticketed", result)
        return {"status": "ticketed", "jira_key": key}

    @app.post("/assistant")
    def assistant(body: Question):
        """Help chatbot. Read-only: it can explain the app and look at the history."""
        try:
            answer = assistant_reply(body.question, [x.model_dump() for x in body.history],
                                     store.history(), s)
        except Exception as exc:
            logging.getLogger("bankops").warning("Assistant failed: %s", mask(str(exc)))
            raise HTTPException(502, explain_failure(exc)[1]) from exc
        return {"answer": answer}

    return app