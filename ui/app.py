"""Streamlit front end. Talks to the API only."""
import os
import time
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
    st.code(draft["description"], language=None)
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
        st.success(f"Jira updated: {result['jira_key']}")
    elif item["status"] == "rejected":
        st.info("Rejected. Nothing was sent to Jira.")


st.set_page_config(page_title="BankOpsAI", page_icon="🏦", layout="wide")
st.title("🏦 BankOpsAI")
st.caption("Incident investigation on synthetic data. A human approves every Jira action.")
if password := os.getenv("UI_PASSWORD"):  # set this on any public deployment
    if st.text_input("Demo password", type="password") != password:
        st.stop()
new, history = st.tabs(["Investigate", "History"])

with new:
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

with history:
    rows = call("GET", "/investigations")
    if rows:
        st.dataframe(rows, use_container_width=True, hide_index=True)
        picked = st.selectbox("Open an investigation", [r["id"] for r in rows])
        if st.button("Open"):
            st.session_state.current = picked
            st.rerun()
    else:
        st.info("No investigations yet.")
