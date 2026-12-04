"""Streamlit front end. Talks to the API only."""
import os
import time
from datetime import date
from pathlib import Path

import httpx
import streamlit as st
from dotenv import load_dotenv

load_dotenv()
API = os.getenv("API_URL", "http://localhost:8000")
HEADERS = {"X-API-Key": os.getenv("BANKOPS_API_KEY", "")}
SCENARIOS = Path(os.getenv("BANKOPS_DATA_DIR", "data")) / "scenarios"
ICONS = {"Critical": "🔴", "High": "🟠", "Medium": "🟡", "Low": "🟢"}


def call(method: str, path: str, **kwargs):
    try:
        response = httpx.request(method, API + path, headers=HEADERS, timeout=60, **kwargs)
        response.raise_for_status()
        return response.json()
    except httpx.HTTPStatusError as exc:
        st.error(f"{exc.response.status_code}: {exc.response.json().get('detail', 'error')}")
    except httpx.HTTPError:
        st.error(f"Cannot reach the API at {API}")
    st.stop()


def progress_lines(audit: list[dict]) -> list[str]:
    lines = []
    for e in audit:
        d = e["detail"] or {}
        if e["action"] == "parsed":
            lines.append(f"✅ Parsed {d['lines']} log lines, {d['errors']} errors")
        elif e["action"] == "agent_started":
            lines.append(f"⏳ {d['agent']}: {d['step']}")
        elif e["action"] == "agent_finished":
            lines.append(f"✅ {d['agent']}: {d['step']} ({d['seconds']}s, {d['tokens']} tokens)")
        elif e["action"] == "external_error":
            lines.append(f"⚠️ {d['system']} unavailable: {d['error'][:200]}")
        elif e["action"] == "sent_back":
            lines.append("↩️ Sent back for missing evidence")
        elif e["action"] == "run_failed":
            lines.append(f"❌ {d['error']}")
    return lines


def decided_at(item: dict, action: str) -> str:
    """Time of the approval or rejection from the audit trail, shown in UTC."""
    ts = next((e["ts"] for e in item["audit"] if e["action"] == action), "")
    return f" ({ts.replace('T', ' ')[:16]} UTC)" if ts else ""


def show_report(item: dict):
    result = item["result"]
    report, draft = result["report"], result["jira"]
    if result["mode"]["llm"] == "stub":
        st.warning("Offline stub mode: results come from rules and runbook matching, not an LLM.")
    st.subheader(report["title"])
    a, b, c = st.columns(3)
    a.metric("Severity", f"{ICONS[report['severity']]} {report['severity']}")
    b.metric("Time to report", f"{result['metrics']['seconds']} s")
    c.metric("Tokens", result["metrics"]["tokens"])
    st.write(report["summary"])
    st.markdown("#### Root-cause hypotheses")
    for i, h in enumerate(report["hypotheses"], 1):
        with st.expander(f"{i}. {h['cause']} · {h['confidence']} confidence", expanded=i == 1):
            st.write(h["reasoning"])
            st.caption("Evidence")
            st.code("\n".join(h["evidence"]), language=None)
    for heading, key in (("Findings", "findings"), ("Recommended actions", "recommendations"),
                         ("Information gaps", "information_gaps")):
        if report[key]:
            st.markdown(f"#### {heading}")
            for text in report[key]:
                st.text(f"• {text}")

    st.markdown("#### Jira ticket draft")
    st.text(draft["summary"])
    st.code(draft["description"], language=None, wrap_lines=True)
    if item["status"] == "awaiting_approval":
        key = st.text_input("Existing issue key (leave empty to create a new ticket)")
        yes, no = st.columns(2)
        if yes.button("Approve", type="primary", use_container_width=True):
            call("POST", f"/investigations/{item['id']}/decision",
                 json={"approve": True, "existing_issue_key": key or None})
            st.rerun()
        if no.button("Reject", use_container_width=True):
            call("POST", f"/investigations/{item['id']}/decision", json={"approve": False})
            st.rerun()
    elif item["status"] == "ticketed":
        st.success(f"Approved{decided_at(item, 'approved')}. Jira updated: {result['jira_key']}")
    elif item["status"] == "rejected":
        st.info(f"Rejected{decided_at(item, 'rejected')}. Nothing was sent to Jira.")


st.set_page_config(page_title="BankOpsAI", page_icon="🏦", layout="wide")
st.title("🏦 BankOpsAI")
st.caption("Incident investigation on synthetic data. A human approves every Jira action.")
if password := os.getenv("UI_PASSWORD"):  # set this on any public deployment
    if st.text_input("Demo password", type="password") != password:
        st.stop()


def open_item(iid: str):
    """Button callback: show a saved investigation on the Investigate page."""
    st.session_state.current = iid
    st.session_state.page = "Investigate"


st.sidebar.title("BankOpsAI")
page = st.sidebar.radio("Menu", ["Investigate", "History"], key="page")
st.sidebar.caption("Five agents, evidence-backed reports, human approval.")

if page == "Investigate":
    st.header("Investigate")
    samples = sorted(p.name for p in SCENARIOS.glob("*") if p.is_dir())
    choice = st.selectbox("Load a sample incident", ["(upload my own)", *samples])
    folder = SCENARIOS / choice
    sample = choice != "(upload my own)"
    description = st.text_area(
        "Incident description", (folder / "description.txt").read_text() if sample else "")
    upload = None if sample else st.file_uploader("Logs", type=["log", "txt", "json", "csv"])
    if st.button("Start investigation", type="primary"):
        if len(description.strip()) < 5 or not (sample or upload):
            st.error("Add a description and a log file.")
        else:
            if sample:
                files = {
                    "logs": ("app.log", (folder / "app.log").read_bytes()),
                    "sentry_file": ("sentry.json", (folder / "sentry.json").read_bytes()),
                }
            else:
                files = {"logs": (upload.name, upload.getvalue())}
            st.session_state.current = call(
                "POST", "/investigations", data={"description": description}, files=files)["id"]

    if iid := st.session_state.get("current"):
        item = call("GET", f"/investigations/{iid}")
        with st.status(f"Investigation {iid}: {item['status']}",
                       expanded=item["status"] == "running"):
            for line in progress_lines(item["audit"]):
                st.text(line)
        if item["status"] == "running":
            time.sleep(1.5)
            st.rerun()
        elif item["result"]:
            show_report(item)

if page == "History":
    st.header("History")
    rows = call("GET", "/investigations")
    if not rows:
        st.info("No investigations yet.")
    else:
        days = [date.fromisoformat(r["created"][:10]) for r in rows]
        first_day, last_day = min(days), max(days)
        statuses = sorted({r["status"] for r in rows})
        c1, c2, c3 = st.columns(3)
        text = c1.text_input("Search", placeholder="id, description or status")
        span = c2.date_input("Date range", (first_day, last_day), min_value=first_day,
                             max_value=max(last_day, date.today()))
        chosen = c3.multiselect("Status", statuses, default=statuses)
        picked_days = list(span) if isinstance(span, (list, tuple)) else [span]
        start, end = picked_days[0], picked_days[-1]  # one date while the range is half-picked
        needle = text.strip().lower()
        shown = [
            r for r in rows
            if start.isoformat() <= r["created"][:10] <= end.isoformat()
            and r["status"] in chosen
            and (not needle or needle in f"{r['id']} {r['description']} {r['status']}".lower())
        ]
        st.caption(f"{len(shown)} of {len(rows)} investigations")
        if shown:
            st.caption("Click a row to select it, then press Open.")
            display = [{**r, "created": r["created"].replace("T", " ")[:16],
                        "decided": (r.get("decided") or "").replace("T", " ")[:16]} for r in shown]
            table = st.dataframe(
                display, use_container_width=True, hide_index=True,
                column_order=["id", "created", "description", "status", "decided"],
                on_select="rerun", selection_mode="single-row", key="history_table")
            chosen_rows = table.selection.rows
            st.button("Open", disabled=not chosen_rows, on_click=open_item,
                      args=(shown[chosen_rows[0]]["id"] if chosen_rows else "",))
        else:
            st.info("No investigations match the filters.")