import json

import httpx
import pytest
from fastapi.testclient import TestClient

from bankops.api import create_app
from bankops.integrations import JiraClient, SentryClient

KEY = {"X-API-Key": "test-key"}


@pytest.fixture
def client(settings):
    return TestClient(create_app(settings, background=False))


def submit(client, scenario, name="app.log", content=None):
    return client.post(
        "/investigations", headers=KEY, data={"description": scenario["description"]},
        files={"logs": (name, content if content is not None else scenario["log"].encode())})


def test_every_endpoint_needs_the_key(client):
    assert client.get("/health").status_code == 401
    assert client.get("/investigations", headers={"X-API-Key": "no"}).status_code == 401
    assert client.post("/investigations/x/decision", json={"approve": True}).status_code == 401


@pytest.mark.parametrize("name,content,code", [
    ("a.exe", b"x", 415), ("a.log", b"\xff\xfe\x00bad", 400), ("a.log", b"   ", 400),
    ("a.log", b"x" * (10 * 1024 * 1024 + 1), 413)], ids=["type", "utf8", "empty", "size"])
def test_rejects_bad_uploads(client, scenario, name, content, code):
    assert submit(client, scenario, name, content).status_code == code


def test_approval_flow_and_audit(client, scenario):
    iid = submit(client, scenario).json()["id"]
    item = client.get(f"/investigations/{iid}", headers=KEY).json()
    assert item["status"] == "awaiting_approval", item["audit"]
    assert not any(e["detail"].get("op") == "write" for e in item["audit"])
    url = f"/investigations/{iid}/decision"
    done = client.post(url, headers=KEY, json={"approve": True}).json()
    assert done["status"] == "ticketed" and done["jira_key"]
    assert client.post(url, headers=KEY, json={"approve": True}).status_code == 409
    actions = [e["action"] for e in
               client.get(f"/investigations/{iid}", headers=KEY).json()["audit"]]
    assert {"submitted", "run_completed", "approved", "external_call"} <= set(actions)


def test_reject_writes_nothing(client, scenario):
    iid = submit(client, scenario).json()["id"]
    r = client.post(f"/investigations/{iid}/decision", headers=KEY, json={"approve": False})
    assert r.json() == {"status": "rejected"}


def test_failed_jira_write_can_be_retried(client, scenario):
    iid = submit(client, scenario).json()["id"]
    url = f"/investigations/{iid}/decision"
    bad = client.post(url, headers=KEY, json={"approve": True, "existing_issue_key": "NO-1"})
    assert bad.status_code == 502
    assert client.post(url, headers=KEY, json={"approve": True}).status_code == 200


def test_real_jira_client_requests(settings):
    seen = []

    def handler(request):
        seen.append(request)
        if "search" in request.url.path:
            return httpx.Response(200, json={"issues": [{"key": "OPS-1",
                                                         "fields": {"summary": "old"}}]})
        return httpx.Response(201, json={"key": "OPS-2"})

    settings.jira_url = "https://x.atlassian.net"
    jira = JiraClient(settings, transport=httpx.MockTransport(handler))
    assert jira.search('deadlock" OR 1=1')[0]["key"] == "OPS-1"
    assert jira.create("s", "line1\nline2", "High") == "OPS-2"
    assert jira.comment("OPS-2", "note") == "OPS-2"
    assert '"' not in seen[0].url.params["jql"].split('text ~ "')[1].split('" ORDER')[0]
    assert json.loads(seen[1].content)["fields"]["description"]["type"] == "doc"


def test_real_sentry_client_maps_and_masks(settings):
    payload = [{"eventID": "abc", "dateCreated": "2026-11-01T10:00:00Z",
                "title": "fail for ali@example.com", "tags": [{"key": "service", "value": "Pay"}]}]
    transport = httpx.MockTransport(lambda r: httpx.Response(200, json=payload))
    (event,) = SentryClient(settings, transport=transport).events(service="Pay")
    assert event["id"] == "abc" and "[EMAIL]" in event["message"]
