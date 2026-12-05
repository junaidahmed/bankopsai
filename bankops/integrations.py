"""Sentry (read) and Jira (read; write only from the approval endpoint). Real and mock clients."""
import json
import re
import uuid
from pathlib import Path

import httpx

from .config import Settings
from .masking import mask, mask_obj

ISSUE_KEY = re.compile(r"[A-Z][A-Z0-9]*-\d+")


def _adf_text(node) -> str:
    """Plain text of a Jira description, which is either a string or an Atlassian document."""
    if not node:
        return ""
    if isinstance(node, str):
        return node
    if node.get("type") == "text":
        return node.get("text", "")
    if node.get("type") == "hardBreak":
        return "\n"
    inner = "".join(_adf_text(child) for child in node.get("content", []))
    return inner + "\n" if node.get("type") in ("paragraph", "heading", "listItem", "codeBlock") \
        else inner


class MockSentryClient:
    def __init__(self, events: list[dict] | None = None):
        self.events_data = events or []

    def events(self, service: str = "", start: str = "", end: str = "") -> list[dict]:
        out = []
        for e in self.events_data:
            ts = e.get("timestamp", "").replace(" ", "T")
            if service and e.get("service") != service:
                continue
            if (start and ts < start) or (end and ts[: len(end)] > end):
                continue
            out.append(e)
        return mask_obj(out)


class SentryClient:
    def __init__(self, s: Settings, transport: httpx.BaseTransport | None = None):
        self.path = f"/api/0/projects/{s.sentry_org}/{s.sentry_project}/events/"
        self.http = httpx.Client(
            base_url=s.sentry_url, timeout=20, transport=transport,
            headers={"Authorization": f"Bearer {s.sentry_token}"},
        )

    def events(self, service: str = "", start: str = "", end: str = "") -> list[dict]:
        response = self.http.get(self.path, params={"full": "true"})
        response.raise_for_status()
        out = []
        for raw in response.json():
            tags = {t["key"]: t["value"] for t in raw.get("tags", [])}
            event = {
                "id": raw.get("eventID") or raw.get("id"),
                "timestamp": raw.get("dateCreated", ""),
                "service": tags.get("service", ""),
                "message": raw.get("title") or raw.get("message", ""),
                "tags": tags,
            }
            ts = event["timestamp"]
            if service and event["service"] != service:
                continue
            if (start and ts < start) or (end and ts[: len(end)] > end):
                continue
            out.append(event)
        return mask_obj(out[:25])


class MockJiraClient:
    """File-backed when `path` is given, so tickets survive a restart."""

    def __init__(self, path: str | None = None):
        self.path = Path(path) if path else None
        self.issues: dict[str, dict] = {}
        if self.path and self.path.exists():
            self.issues = json.loads(self.path.read_text())

    def _save(self):
        if self.path:
            self.path.write_text(json.dumps(self.issues, indent=2))

    def search(self, query: str) -> list[dict]:
        terms = [t for t in query.lower().split() if len(t) > 3]
        return [
            {"key": k, "summary": v["summary"]}
            for k, v in self.issues.items()
            if any(t in (v["summary"] + v["description"]).lower() for t in terms)
        ][:5]

    def create(self, summary: str, description: str, severity: str) -> str:
        key = f"MOCK-{uuid.uuid4().hex[:6].upper()}"
        self.issues[key] = {"summary": summary, "description": description,
                            "severity": severity, "comments": []}
        self._save()
        return key

    def add_external(self, summary: str, description: str = "") -> str:
        """A ticket somebody else created in Jira, for tests and the mock demo."""
        key = f"MOCK-{uuid.uuid4().hex[:6].upper()}"
        self.issues[key] = {"summary": summary, "description": description, "severity": "",
                            "comments": [], "external": True}
        self._save()
        return key

    def new_issues(self, days: int = 2) -> list[dict]:
        return [{"key": k, "summary": v["summary"], "description": v["description"],
                 "reporter": "Mock user", "created": "", "status": "To Do", "priority": None,
                 "url": ""} for k, v in self.issues.items() if v.get("external")]

    def status(self, keys: list[str]) -> dict[str, dict]:
        """Mock tickets never change in Jira, so they stay 'To Do' and unassigned."""
        return {k: {"status": self.issues[k].get("status", "To Do"), "assignee": None,
                    "reporter": None, "priority": None, "resolution": None, "created": "",
                    "updated": "", "due": None, "url": ""}
                for k in keys if k in self.issues}

    def comment(self, key: str, body: str) -> str:
        if key not in self.issues:
            raise ValueError(f"Unknown issue {key}")
        self.issues[key]["comments"].append(body)
        self._save()
        return key

    def closing_options(self, key: str) -> list[dict]:
        """Statuses this ticket can be moved to that count as finished."""
        if key not in self.issues:
            raise ValueError(f"Unknown issue {key}")
        return [{"id": "11", "status": "Won't Do"}, {"id": "12", "status": "Done"}]

    def move(self, key: str, transition_id: str) -> str:
        names = {o["id"]: o["status"] for o in self.closing_options(key)}
        self.issues[key]["status"] = names[transition_id]
        self._save()
        return names[transition_id]


def _adf(text: str) -> dict:
    """Jira Cloud v3 needs Atlassian Document Format."""
    return {"type": "doc", "version": 1, "content": [
        {"type": "paragraph", "content": [{"type": "text", "text": line}]}
        for line in text.splitlines() if line.strip()
    ]}


class JiraClient:
    def __init__(self, s: Settings, transport: httpx.BaseTransport | None = None):
        self.project = s.jira_project
        self.base = s.jira_url.rstrip("/")
        self.http = httpx.Client(base_url=s.jira_url, timeout=20, transport=transport,
                                 auth=(s.jira_email, s.jira_token))

    def _send(self, method: str, url: str, **kwargs) -> dict:
        response = self.http.request(method, url, **kwargs)
        response.raise_for_status()
        return response.json()

    def search(self, query: str) -> list[dict]:
        words = " ".join(w for w in query.split() if w.isalnum())[:100]
        jql = f'project = "{self.project}" AND text ~ "{words}" ORDER BY created DESC'
        data = self._send("GET", "/rest/api/3/search/jql",
                          params={"jql": jql, "maxResults": 5, "fields": "summary"})
        return [{"key": i["key"], "summary": mask(i["fields"]["summary"])}
                for i in data.get("issues", [])]

    def status(self, keys: list[str]) -> dict[str, dict]:
        """Current status, assignee and priority of tickets, read straight from Jira."""
        keys = [k for k in keys if ISSUE_KEY.fullmatch(k)][:100]
        if not keys:
            return {}
        data = self._send("GET", "/rest/api/3/search/jql", params={
            "jql": f"key in ({','.join(keys)})", "maxResults": len(keys),
            "fields": "status,assignee,reporter,priority,resolution,created,updated,duedate"})
        out = {}
        for issue in data.get("issues", []):
            f = issue["fields"]
            out[issue["key"]] = {
                "status": (f.get("status") or {}).get("name", ""),
                "assignee": (f.get("assignee") or {}).get("displayName"),
                "reporter": (f.get("reporter") or {}).get("displayName"),
                "priority": (f.get("priority") or {}).get("name"),
                "resolution": (f.get("resolution") or {}).get("name"),
                "created": f.get("created", ""),
                "updated": f.get("updated", ""),
                "due": f.get("duedate"),
                "url": f"{self.base}/browse/{issue['key']}"}
        return out

    def new_issues(self, days: int = 2) -> list[dict]:
        """Recent tickets that people created in Jira, not the ones this app created."""
        jql = (f'project = "{self.project}" AND created >= -{int(days)}d '
               f'AND (labels is EMPTY OR labels != "bankopsai") ORDER BY created ASC')
        data = self._send("GET", "/rest/api/3/search/jql", params={
            "jql": jql, "maxResults": 50,
            "fields": "summary,description,reporter,created,status,priority"})
        out = []
        for issue in data.get("issues", []):
            f = issue["fields"]
            out.append({
                "key": issue["key"], "summary": f.get("summary") or "",
                "description": _adf_text(f.get("description")).strip(),
                "reporter": (f.get("reporter") or {}).get("displayName"),
                "created": f.get("created", ""),
                "status": (f.get("status") or {}).get("name", ""),
                "priority": (f.get("priority") or {}).get("name"),
                "url": f"{self.base}/browse/{issue['key']}"})
        return out

    def create(self, summary: str, description: str, severity: str) -> str:
        fields = {
            "project": {"key": self.project},
            "issuetype": {"name": "Task"},
            "summary": summary,
            "description": _adf(description),
            "labels": ["bankopsai", f"severity-{severity.lower()}"],
        }
        return self._send("POST", "/rest/api/3/issue", json={"fields": fields})["key"]

    def comment(self, key: str, body: str) -> str:
        self._send("POST", f"/rest/api/3/issue/{key}/comment", json={"body": _adf(body)})
        return key

    def closing_options(self, key: str) -> list[dict]:
        """Statuses this ticket can be moved to that Jira counts as finished (category Done).
        Read from the ticket's own workflow, so no transition ids are hard-coded."""
        data = self._send("GET", f"/rest/api/3/issue/{key}/transitions")
        return [{"id": t["id"], "status": t["to"]["name"]}
                for t in data.get("transitions", [])
                if t.get("to", {}).get("statusCategory", {}).get("key") == "done"]

    def move(self, key: str, transition_id: str) -> str:
        options = {o["id"]: o["status"] for o in self.closing_options(key)}
        if transition_id not in options:
            raise ValueError("That status is not available for this ticket")
        self.http.post(f"/rest/api/3/issue/{key}/transitions",
                       json={"transition": {"id": transition_id}}).raise_for_status()
        return options[transition_id]


# Best "not an incident" outcome first; plain Done only as a last resort.
CLOSING_PREFERENCE = ["won't do", "wont do", "declined", "cancelled", "canceled", "rejected",
                      "not a bug", "invalid", "closed", "done"]


def default_closing(options: list[dict]) -> dict | None:
    """The option that best says 'this was not an incident'."""
    for wanted in CLOSING_PREFERENCE:
        for o in options:
            if o["status"].lower() == wanted:
                return o
    return options[0] if options else None


def make_sentry(s: Settings, events: list[dict] | None = None):
    return SentryClient(s) if s.sentry_mode == "real" else MockSentryClient(events)


def make_jira(s: Settings):
    if s.jira_mode == "real":
        return JiraClient(s)
    return MockJiraClient(str(Path(s.db_path).with_suffix(".jira.json")))
