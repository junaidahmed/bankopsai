import json

import httpx
import pytest
from fastapi.testclient import TestClient

from bankops.api import create_app
from bankops.integrations import JiraClient, SentryClient, default_closing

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
    assert client.get("/jira/status").status_code == 401
    assert client.post("/jira/sync").status_code == 401
    assert client.post("/investigations/x/start").status_code == 401
    assert client.post("/investigations/x/dismiss").status_code == 401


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


def test_jira_status_follows_tickets_created_by_the_app(client, scenario):
    assert client.get("/jira/status", headers=KEY).json() == {}
    iid = submit(client, scenario).json()["id"]
    key = client.post(f"/investigations/{iid}/decision", headers=KEY,
                      json={"approve": True}).json()["jira_key"]
    info = client.get("/jira/status", headers=KEY).json()[key]
    assert info["status"] == "To Do" and info["assignee"] is None


def test_real_jira_client_reads_status_and_assignee(settings):
    seen = []

    def handler(request):
        seen.append(request)
        issue = {"key": "OPS-7", "fields": {
            "status": {"name": "In Progress"}, "assignee": {"displayName": "Ali Khan"},
            "reporter": {"displayName": "Jira Bot"}, "priority": None, "resolution": None,
            "created": "2026-12-04T09:00:00.000+0000", "updated": "2026-12-05T10:00:00.000+0000",
            "duedate": "2026-12-10"}}
        return httpx.Response(200, json={"issues": [issue]})

    settings.jira_url = "https://x.atlassian.net/"
    jira = JiraClient(settings, transport=httpx.MockTransport(handler))
    info = jira.status(["OPS-7", "bad key) OR (1=1"])["OPS-7"]
    assert info["status"] == "In Progress" and info["assignee"] == "Ali Khan"
    assert info["reporter"] == "Jira Bot" and info["resolution"] is None
    assert info["due"] == "2026-12-10" and info["created"].startswith("2026-12-04")
    assert info["priority"] is None and info["url"] == "https://x.atlassian.net/browse/OPS-7"
    assert seen[0].url.params["jql"] == "key in (OPS-7)"
    assert jira.status(["not valid"]) == {} and len(seen) == 1


@pytest.fixture
def jira_inbox(settings):
    """An app whose Jira already holds two tickets that people created themselves."""
    from pathlib import Path

    from bankops.integrations import MockJiraClient

    mock = MockJiraClient(str(Path(settings.db_path).with_suffix(".jira.json")))
    first = mock.add_external("Balance enquiry slow", "Customers see timeouts after 9 AM")
    second = mock.add_external("Printer jam on floor 2", "Not a banking incident")
    return TestClient(create_app(settings, background=False)), first, second


def test_new_jira_tickets_are_imported_once(jira_inbox):
    client, first, second = jira_inbox
    assert client.post("/jira/sync", headers=KEY).json() == {"imported": 2}
    assert client.post("/jira/sync", headers=KEY).json() == {"imported": 0}
    rows = {r["imported_key"]: r for r in client.get("/investigations", headers=KEY).json()}
    assert rows[first]["status"] == "inbox" and "timeouts" in rows[first]["description"]
    assert set(rows) == {first, second}


def test_inbox_ticket_can_be_investigated_and_approved_onto_the_same_ticket(jira_inbox):
    client, first, _ = jira_inbox
    client.post("/jira/sync", headers=KEY)
    iid = next(r["id"] for r in client.get("/investigations", headers=KEY).json()
               if r["imported_key"] == first)
    started = client.post(f"/investigations/{iid}/start", headers=KEY)
    assert started.status_code == 202
    assert client.get(f"/investigations/{iid}", headers=KEY).json()["status"] == "awaiting_approval"
    assert client.post(f"/investigations/{iid}/start", headers=KEY).status_code == 409
    done = client.post(f"/investigations/{iid}/decision", headers=KEY,
                       json={"approve": True, "existing_issue_key": first})
    assert done.json()["jira_key"] == first
    assert client.post("/jira/sync", headers=KEY).json() == {"imported": 0}  # not re-imported


def test_inbox_ticket_can_be_dismissed_and_stays_dismissed(jira_inbox):
    client, _, second = jira_inbox
    client.post("/jira/sync", headers=KEY)
    iid = next(r["id"] for r in client.get("/investigations", headers=KEY).json()
               if r["imported_key"] == second)
    url = f"/investigations/{iid}/dismiss"
    assert client.post(url, headers=KEY).status_code == 422  # a reason is required
    assert client.post(url, headers=KEY, json={"reason": " "}).status_code == 422
    reason = {"reason": "Printer problem, not an incident"}
    assert client.post(url, headers=KEY, json=reason).status_code == 200
    audit = client.get(f"/investigations/{iid}", headers=KEY).json()["audit"]
    assert [e["detail"] for e in audit if e["action"] == "dismissed"] == [reason]
    assert client.post(url, headers=KEY, json=reason).status_code == 409
    assert client.post(f"/investigations/{iid}/start", headers=KEY).status_code == 409
    assert client.post("/jira/sync", headers=KEY).json() == {"imported": 0}


def test_real_jira_client_lists_tickets_people_created(settings):
    seen = []

    def handler(request):
        seen.append(request)
        body = {"type": "doc", "version": 1, "content": [
            {"type": "paragraph", "content": [{"type": "text", "text": "Line one"}]},
            {"type": "paragraph", "content": [{"type": "text", "text": "Line two"}]}]}
        issue = {"key": "OPS-9", "fields": {"summary": "Slow", "description": body,
                                            "reporter": {"displayName": "Sara"},
                                            "created": "2026-12-05T09:00:00.000+0000",
                                            "status": {"name": "To Do"}, "priority": None}}
        return httpx.Response(200, json={"issues": [issue]})

    settings.jira_url = "https://x.atlassian.net"
    jira = JiraClient(settings, transport=httpx.MockTransport(handler))
    (issue,) = jira.new_issues(3)
    assert issue["description"] == "Line one\nLine two" and issue["reporter"] == "Sara"
    jql = seen[0].url.params["jql"]
    assert "created >= -3d" in jql and 'labels != "bankopsai"' in jql


def _mock_jira(settings):
    from pathlib import Path

    from bankops.integrations import MockJiraClient

    return MockJiraClient(str(Path(settings.db_path).with_suffix(".jira.json")))


def _inbox_id(client, key):
    client.post("/jira/sync", headers=KEY)
    return next(r["id"] for r in client.get("/investigations", headers=KEY).json()
                if r["imported_key"] == key)


def test_dismiss_can_also_comment_and_close_the_jira_ticket(jira_inbox, settings):
    client, _, second = jira_inbox
    iid = _inbox_id(client, second)
    options = client.get(f"/investigations/{iid}/jira/options", headers=KEY).json()
    assert options["key"] == second and options["default"] == "Won't Do"
    assert options["options"] == ["Won't Do", "Done"]
    out = client.post(f"/investigations/{iid}/dismiss", headers=KEY,
                      json={"reason": "Printer problem", "update_jira": True})
    assert out.json()["jira"] == {"updated": True, "commented": True, "status": "Won't Do",
                                  "error": ""}
    issue = _mock_jira(settings).issues[second]
    assert issue["status"] == "Won't Do"
    assert "Printer problem" in issue["comments"][0]  # the reason is on the ticket
    audit = client.get(f"/investigations/{iid}", headers=KEY).json()["audit"]
    assert [e["action"] for e in audit][-2:] == ["dismissed", "jira_updated"]


def test_dismiss_leaves_jira_alone_unless_asked_and_picks_the_chosen_status(jira_inbox, settings):
    client, first, second = jira_inbox
    iid = _inbox_id(client, second)
    out = client.post(f"/investigations/{iid}/dismiss", headers=KEY, json={"reason": "Not ours"})
    assert out.json()["jira"]["updated"] is False
    assert _mock_jira(settings).issues[second].get("status") is None
    assert _mock_jira(settings).issues[second]["comments"] == []
    iid2 = _inbox_id(client, first)
    out = client.post(f"/investigations/{iid2}/dismiss", headers=KEY,
                      json={"reason": "Just a question", "update_jira": True, "status": "done"})
    assert out.json()["jira"]["status"] == "Done"


def test_jira_trouble_never_blocks_the_local_dismiss(jira_inbox, settings, monkeypatch):
    from bankops.integrations import MockJiraClient

    client, _, second = jira_inbox
    iid = _inbox_id(client, second)

    def broken(self, key):
        raise RuntimeError("Jira is down")

    monkeypatch.setattr(MockJiraClient, "closing_options", broken)
    out = client.post(f"/investigations/{iid}/dismiss", headers=KEY,
                      json={"reason": "Printer problem", "update_jira": True})
    assert out.status_code == 200 and out.json()["status"] == "dismissed"
    assert out.json()["jira"]["updated"] is False and "Jira is down" in out.json()["jira"]["error"]
    item = client.get(f"/investigations/{iid}", headers=KEY).json()
    assert item["status"] == "dismissed"
    assert [e["detail"]["error"] for e in item["audit"] if e["action"] == "jira_updated"] == [
        "Jira is down"]


def test_real_jira_client_lists_closing_statuses_and_moves_the_ticket(settings):
    seen = []

    def handler(request):
        seen.append((request.method, request.url.path))
        if request.method == "GET":
            return httpx.Response(200, json={"transitions": [
                {"id": "21", "to": {"name": "In Progress",
                                    "statusCategory": {"key": "indeterminate"}}},
                {"id": "31", "to": {"name": "Done", "statusCategory": {"key": "done"}}},
                {"id": "41", "to": {"name": "Won't Do", "statusCategory": {"key": "done"}}}]})
        return httpx.Response(204)

    settings.jira_url = "https://x.atlassian.net"
    jira = JiraClient(settings, transport=httpx.MockTransport(handler))
    options = jira.closing_options("KAN-5")
    assert [o["status"] for o in options] == ["Done", "Won't Do"]  # In Progress is not a close
    assert default_closing(options)["status"] == "Won't Do"
    assert jira.move("KAN-5", "41") == "Won't Do"
    assert seen[-1] == ("POST", "/rest/api/3/issue/KAN-5/transitions")
    with pytest.raises(ValueError):
        jira.move("KAN-5", "21")  # not a closing status for this ticket


def _fail_then_work(monkeypatch, message):
    import bankops.api as api

    real = api.investigate
    calls = {"n": 0}

    def flaky(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError(message)
        return real(*args, **kwargs)

    monkeypatch.setattr(api, "investigate", flaky)


def test_failed_run_because_of_the_key_can_be_run_again(jira_inbox, monkeypatch):
    _fail_then_work(monkeypatch, "Error code: 401 - Your API key has been invalidated. "
                                 "token_invalidated")
    client, _, second = jira_inbox
    iid = _inbox_id(client, second)
    assert client.post(f"/investigations/{iid}/start", headers=KEY).status_code == 202
    row = next(r for r in client.get("/investigations", headers=KEY).json() if r["id"] == iid)
    assert row["status"] == "failed" and row["failure_kind"] == "service"
    assert "key was rejected" in row["failure"] and row["imported_key"] == second
    assert client.post(f"/investigations/{iid}/retry", headers=KEY).status_code == 202
    item = client.get(f"/investigations/{iid}", headers=KEY).json()
    assert item["status"] == "awaiting_approval"
    actions = [e["action"] for e in item["audit"]]
    assert actions.count("run_failed") == 1 and actions.count("retried") == 1
    assert client.post(f"/investigations/{iid}/retry", headers=KEY).status_code == 409


def test_rejected_report_is_an_analysis_failure_and_can_also_be_retried(client, scenario,
                                                                       monkeypatch):
    _fail_then_work(monkeypatch, "Report rejected, hypotheses lack evidence: x")
    iid = submit(client, scenario).json()["id"]
    row = next(r for r in client.get("/investigations", headers=KEY).json() if r["id"] == iid)
    assert row["failure_kind"] == "analysis" and row["status"] == "failed"
    assert client.post(f"/investigations/{iid}/retry", headers=KEY).status_code == 202
    assert client.get(f"/investigations/{iid}", headers=KEY).json()["status"] == "awaiting_approval"


def test_failed_imported_ticket_can_be_dismissed(jira_inbox, monkeypatch):
    _fail_then_work(monkeypatch, "503 UNAVAILABLE")
    client, _, second = jira_inbox
    iid = _inbox_id(client, second)
    client.post(f"/investigations/{iid}/start", headers=KEY)
    out = client.post(f"/investigations/{iid}/dismiss", headers=KEY, json={"reason": "Not needed"})
    assert out.status_code == 200
    assert client.get(f"/investigations/{iid}", headers=KEY).json()["status"] == "dismissed"


def test_earlier_upload_can_be_run_again_as_a_new_investigation(client, scenario):
    first = submit(client, scenario, name="payments.log").json()["id"]
    sample = client.post("/investigations", headers=KEY, data={
        "description": scenario["description"], "source": "sample"},
        files={"logs": ("app.log", scenario["log"].encode())}).json()["id"]
    rows = {r["id"]: r for r in client.get("/investigations", headers=KEY).json()}
    assert rows[first]["source"] == "upload" and rows[first]["file"] == "payments.log"
    assert rows[first]["has_input"] is True and rows[sample]["source"] == "sample"
    new = client.post(f"/investigations/{first}/again", headers=KEY).json()["id"]
    assert new != first
    item = client.get(f"/investigations/{new}", headers=KEY).json()
    assert item["status"] == "awaiting_approval" and item["description"] == scenario["description"]
    again = next(e for e in item["audit"] if e["action"] == "submitted")["detail"]
    assert again["again_of"] == first and again["file"] == "payments.log"
    assert client.post("/investigations/nope/again", headers=KEY).status_code == 404
    assert client.post("/investigations", headers=KEY, data={
        "description": scenario["description"], "source": "hack"},
        files={"logs": ("a.log", b"x")}).status_code == 422


def test_run_inputs_live_in_the_database_not_in_files(client, scenario, settings):
    import os

    from bankops.store import Store

    iid = submit(client, scenario).json()["id"]
    folder = os.path.join(os.path.dirname(settings.db_path), "inputs")
    assert not os.path.exists(folder)
    saved = Store(settings.db_path).load_input(iid)
    assert saved["description"] == scenario["description"] and saved["text"]


def test_inputs_kept_as_files_by_an_earlier_version_move_into_the_database(tmp_path):
    from bankops.store import Store

    folder = tmp_path / "inputs"
    folder.mkdir()
    (folder / "abc123.json").write_text(json.dumps(
        {"description": "Slow balance screen", "text": "line", "name": "a.log", "events": []}))
    (folder / "broken.json").write_text("not json")
    store = Store(str(tmp_path / "t.db"))
    assert store.load_input("abc123")["name"] == "a.log" and store.has_input("abc123")
    assert not (folder / "abc123.json").exists()  # moved, not copied
    assert (folder / "broken.json").exists()  # anything unreadable is left alone


def test_same_file_with_different_records_is_told_apart(client, scenario):
    one = submit(client, scenario, name="a.log", content=b"INFO ok\nERROR bad\n").json()["id"]
    two = submit(client, scenario, name="a.log", content=b"ERROR bad\n").json()["id"]
    rows = {r["id"]: r for r in client.get("/investigations", headers=KEY).json()}
    assert rows[one]["digest"] != rows[two]["digest"]
    assert (rows[one]["records"], rows[two]["records"]) == (2, 1)
    new = client.post(f"/investigations/{one}/again", headers=KEY).json()["id"]
    again = {r["id"]: r for r in client.get("/investigations", headers=KEY).json()}[new]
    assert again["digest"] == rows[one]["digest"]  # a run again groups with the original


def test_the_same_input_is_stored_once_however_often_it_runs(client, scenario, settings):
    import sqlite3

    a = submit(client, scenario, name="a.log", content=b"ERROR bad\n").json()["id"]
    b = submit(client, scenario, name="a.log", content=b"ERROR bad\n").json()["id"]
    c = client.post(f"/investigations/{a}/again", headers=KEY).json()["id"]
    db = sqlite3.connect(settings.db_path)
    assert db.execute("SELECT COUNT(*) FROM input_blobs").fetchone()[0] == 1
    assert db.execute("SELECT COUNT(*) FROM run_inputs").fetchone()[0] == 3
    from bankops.store import Store

    store = Store(settings.db_path)
    assert all(store.load_input(i)["text"] == "ERROR bad\n" for i in (a, b, c))


def test_copies_kept_per_investigation_by_the_previous_version_are_merged(tmp_path):
    import sqlite3

    path = str(tmp_path / "old.db")
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE run_inputs(investigation_id TEXT PRIMARY KEY, payload TEXT)")
    payload = json.dumps({"description": "d", "text": "x\n", "name": "a.log", "events": []})
    db.executemany("INSERT INTO run_inputs VALUES (?, ?)",
                   [("one", payload), ("two", payload), ("three", payload)])
    db.commit()
    db.close()
    from bankops.store import Store

    store = Store(path)
    db = sqlite3.connect(path)
    assert db.execute("SELECT COUNT(*) FROM input_blobs").fetchone()[0] == 1
    assert db.execute("SELECT COUNT(*) FROM run_inputs").fetchone()[0] == 3
    assert store.load_input("two")["text"] == "x\n" and store.has_input("three")


def test_upload_keeps_a_readable_preview_of_the_picked_record(client, scenario):
    preview = {"time": "2026-12-05 09:13:00", "level": "INFO",
               "message": "[AccountService] Scheduled heartbeat", "junk": "dropped"}
    first = client.post("/investigations", headers=KEY, data={
        "description": "[AccountService] Scheduled heartbeat", "preview": json.dumps(preview)},
        files={"logs": ("a.log", b"INFO heartbeat\n")}).json()["id"]
    row = next(r for r in client.get("/investigations", headers=KEY).json() if r["id"] == first)
    assert row["preview"] == {"time": "2026-12-05 09:13:00", "level": "INFO",
                              "message": "[AccountService] Scheduled heartbeat"}
    again = client.post(f"/investigations/{first}/again", headers=KEY).json()["id"]
    row = next(r for r in client.get("/investigations", headers=KEY).json() if r["id"] == again)
    assert row["preview"]["message"] == "[AccountService] Scheduled heartbeat"
    assert client.post("/investigations", headers=KEY, data={
        "description": "x" * 10, "preview": "not json"},
        files={"logs": ("a.log", b"x\n")}).status_code == 202


def test_lines_that_were_investigated_before_are_reported_for_that_file_only(client, scenario):
    submit(client, scenario, name="a.log", content=b"INFO one\nERROR two\n")
    submit(client, scenario, name="b.log", content=b"INFO other\n")
    seen = client.get("/uploads/seen", headers=KEY, params={"file": "a.log"}).json()["lines"]
    assert seen == ["ERROR two", "INFO one"]
    assert client.get("/uploads/seen", headers=KEY, params={"file": "new.log"}).json() == {
        "lines": []}
    assert client.get("/uploads/seen", params={"file": "a.log"}).status_code == 401


def test_env_values_ignore_inline_comments(monkeypatch):
    from bankops.config import Settings
    monkeypatch.setenv("JIRA_SYNC_SECONDS", "60   # how often to check Jira, 0 turns it off")
    monkeypatch.setenv("JIRA_MODE", "real # or mock")
    s = Settings()
    assert s.jira_sync_seconds == 60
    assert s.jira_mode == "real"
