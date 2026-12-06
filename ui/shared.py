"""Shared pieces of the UI: API access, Jira status, progress text and table helpers."""
import os
from contextlib import contextmanager
from datetime import date
from pathlib import Path

import httpx
import streamlit as st
from dotenv import load_dotenv

load_dotenv()
API = os.getenv("API_URL", "http://localhost:8000")
HEADERS = {"X-API-Key": os.getenv("BANKOPS_API_KEY", "")}
SCENARIOS = Path(os.getenv("BANKOPS_DATA_DIR", "data")) / "scenarios"
STATUS_NAMES = {"awaiting_approval": "Awaiting approval", "ticketed": "Approved",
                "rejected": "Rejected", "running": "Running", "failed": "Failed",
                "deciding": "Deciding", "inbox": "From Jira", "dismissed": "Dismissed"}


WAIT_CSS = """<style>
@keyframes bo-in {from {opacity: 0} to {opacity: 1}}
@keyframes bo-spin {to {transform: rotate(360deg)}}
.bo-wait {position: fixed; inset: 0; z-index: 999990; cursor: wait;
  background: rgba(255, 255, 255, .55); animation: bo-in .2s ease .4s backwards;}
.bo-pill {position: fixed; left: 50%; top: 50%; transform: translate(-50%, -50%);
  display: flex; align-items: center; gap: 12px; padding: 14px 22px; border-radius: 12px;
  background: #fff; color: #262730; font-size: 15px; box-shadow: 0 6px 24px rgba(0,0,0,.18);}
.bo-spin {width: 18px; height: 18px; border: 3px solid #d5d8de; border-top-color: #C8374B;
  border-radius: 50%; animation: bo-spin .8s linear infinite;}
</style>"""


def wait_html(text: str) -> str:
    return (f'{WAIT_CSS}<div class="bo-wait"><div class="bo-pill"><span class="bo-spin"></span>'
            f"{text}</div></div>")


@contextmanager
def waiting(text: str = "Please wait..."):
    """Dim the page and show a spinner (like an AJAX loader) while the block runs.
    It only appears if the work takes more than a moment, so quick calls do not flicker."""
    slot = st.empty()
    slot.markdown(wait_html(text), unsafe_allow_html=True)
    try:
        yield
    finally:
        slot.empty()


def call(method: str, path: str, wait: str | None = None, **kwargs):
    """Call the API. Anything that is not a plain read shows the wait screen."""
    if wait is None and method != "GET":
        wait = "Working, please wait..."
    if wait:
        with waiting(wait):
            return call(method, path, wait="", **kwargs)
    try:
        response = httpx.request(method, API + path, headers=HEADERS, timeout=60, **kwargs)
        response.raise_for_status()
        return response.json()
    except httpx.HTTPStatusError as exc:
        st.error(f"{exc.response.status_code}: {exc.response.json().get('detail', 'error')}")
    except httpx.HTTPError:
        st.error(f"Cannot reach the API at {API}")
    st.stop()


def try_call(method: str, path: str, wait: str | None = None,
             **kwargs) -> tuple[dict | None, str]:
    """Like call(), but returns the error text instead of stopping the page."""
    if wait:
        with waiting(wait):
            return try_call(method, path, wait="", **kwargs)
    try:
        response = httpx.request(method, API + path, headers=HEADERS, timeout=60, **kwargs)
        response.raise_for_status()
        return response.json(), ""
    except httpx.HTTPStatusError as exc:
        return None, exc.response.json().get("detail", "error")
    except httpx.HTTPError:
        return None, f"Cannot reach the API at {API}"


def jira_map() -> dict:
    """Live Jira status of the tickets this app created. Empty when Jira cannot be reached."""
    try:
        response = httpx.request("GET", API + "/jira/status", headers=HEADERS, timeout=30)
        response.raise_for_status()
        return response.json()
    except httpx.HTTPError:
        return {}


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
        elif e["action"] == "retried":
            lines.append(f"🔁 Trying again (attempt {d.get('attempt')})")
        elif e["action"] == "imported":
            lines.append(f"📥 Imported from Jira ticket {d.get('key')}")
    return lines



NAVY, GREY, LIGHT = (24, 41, 74), (95, 104, 120), (243, 245, 248)



def column_labels(columns: list[str]) -> dict:
    """Table headers with a capital first letter: created -> Created, jira_status -> Jira status."""
    return {c: st.column_config.Column("ID" if c == "id" else c.replace("_", " ").capitalize())
            for c in columns}


def pick_row(rows: list[dict], key: str, columns: list[str]) -> dict | None:
    """Show rows in a table and return the selected one."""
    display = [{**r, "created": r["created"].replace("T", " ")[:16],
                "decided": (r.get("decided") or "").replace("T", " ")[:16],
                "severity": r.get("severity") or ""}
               for r in rows]
    table = st.dataframe(
        display, use_container_width=True, hide_index=True, column_order=columns,
        column_config=column_labels(columns), on_select="rerun", selection_mode="single-row",
        key=key)
    picked = [i for i in table.selection.rows if i < len(rows)]
    return rows[picked[0]] if picked else None


def filter_rows(rows: list[dict], prefix: str, by_status: bool = True) -> list[dict]:
    """Search, date range and (optionally) status filters for the Approvals and Inquiry pages."""
    days = [date.fromisoformat(r["created"][:10]) for r in rows]
    first_day, last_day = min(days), max(days)
    statuses = sorted({r["status"] for r in rows})
    c1, c2, c3 = st.columns([1.1, 1.1, 1.8])  # a narrow date range
    text = c1.text_input("Search", placeholder="id, description, severity...",
                         key=f"{prefix}_q")
    span = c2.date_input("Date range", (first_day, last_day), key=f"{prefix}_dates")
    # No selection means every status, so the box stays tidy until someone narrows it down.
    chosen = (c3.multiselect("Status", statuses, key=f"{prefix}_status", placeholder="All statuses",
                             format_func=lambda s: STATUS_NAMES.get(s, s.replace("_", " ").title()))
              if by_status else []) or statuses
    picked_days = list(span) if isinstance(span, (list, tuple)) else [span]
    start, end = picked_days[0], picked_days[-1]  # one date while the range is half-picked
    needle = text.strip().lower()
    return [
        r for r in rows
        if start.isoformat() <= r["created"][:10] <= end.isoformat()
        and r["status"] in chosen
        and (not needle or needle in " ".join(str(r.get(k) or "") for k in (
            "id", "description", "status", "severity", "jira", "jira_status", "assignee")).lower())
    ]
