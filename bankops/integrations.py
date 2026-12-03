"""Sentry (read) and Jira (read; write only from the approval endpoint). Real and mock clients."""
import json
import uuid
from pathlib import Path

import httpx

from .config import Settings
from .masking import mask, mask_obj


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

    def comment(self, key: str, body: str) -> str:
        if key not in self.issues:
            raise ValueError(f"Unknown issue {key}")
        self.issues[key]["comments"].append(body)
        self._save()
        return key


def _adf(text: str) -> dict:
    """Jira Cloud v3 needs Atlassian Document Format."""
    return {"type": "doc", "version": 1, "content": [
        {"type": "paragraph", "content": [{"type": "text", "text": line}]}
        for line in text.splitlines() if line.strip()
    ]}


class JiraClient:
    def __init__(self, s: Settings, transport: httpx.BaseTransport | None = None):
        self.project = s.jira_project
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


def make_sentry(s: Settings, events: list[dict] | None = None):
    return SentryClient(s) if s.sentry_mode == "real" else MockSentryClient(events)


def make_jira(s: Settings):
    if s.jira_mode == "real":
        return JiraClient(s)
    return MockJiraClient(str(Path(s.db_path).with_suffix(".jira.json")))
