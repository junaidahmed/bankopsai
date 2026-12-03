"""FastAPI backend. The only place that writes to Jira, and only after approval."""
import json
import logging
import secrets
import threading

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, UploadFile
from pydantic import BaseModel

from .config import Settings
from .integrations import make_jira, make_sentry
from .masking import mask
from .orchestrator import investigate
from .store import Store

ALLOWED = (".log", ".txt", ".json", ".csv")
logging.basicConfig(level=logging.INFO, format="%(message)s")


class Decision(BaseModel):
    approve: bool
    existing_issue_key: str | None = None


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
            store.audit(iid, "run_failed", {"error": mask(str(exc))[:500]})
            store.finish(iid, "failed")

    @app.get("/health")
    def health():
        return {"status": "ok", "llm": s.llm_provider, "sentry": s.sentry_mode,
                "jira": s.jira_mode}

    @app.post("/investigations", status_code=202)
    def submit(description: str = Form(min_length=5, max_length=4000),
               logs: UploadFile = File(),
               sentry_file: UploadFile | None = File(default=None)):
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
        events = []
        if sentry_file is not None and s.sentry_mode != "real":  # demo events for the mock
            try:
                events = json.loads(sentry_file.file.read(1_000_000))
                assert all(isinstance(e, dict) and "id" in e for e in events)
            except Exception as exc:
                raise HTTPException(400, "Sentry file must be a JSON list of events") from exc
        iid = store.create(mask(description))
        store.audit(iid, "submitted", {"file": mask(name), "bytes": len(raw)})
        args = (iid, description, text, name, events)
        if background:
            threading.Thread(target=run, args=args, daemon=True).start()
        else:
            run(*args)
        return {"id": iid}

    @app.get("/investigations")
    def history():
        return store.history()

    @app.get("/investigations/{iid}")
    def get(iid: str):
        item = store.get(iid)
        if not item:
            raise HTTPException(404, "Not found")
        return item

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

    return app
