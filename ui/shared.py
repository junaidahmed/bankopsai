"""Shared pieces of the UI: API access, Jira status, PDF export, tables and the report view."""
import base64
import os
from contextlib import contextmanager
from datetime import UTC, date, datetime
from pathlib import Path

import httpx
import streamlit as st
import streamlit.components.v1 as components
from dotenv import load_dotenv
from fpdf import FPDF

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


def decided_at(item: dict, action: str) -> str:
    """Time of the approval or rejection from the audit trail, shown in UTC."""
    ts = next((e["ts"] for e in item["audit"] if e["action"] == action), "")
    return f" ({ts.replace('T', ' ')[:16]} UTC)" if ts else ""


NAVY, GREY, LIGHT = (24, 41, 74), (95, 104, 120), (243, 245, 248)
SEVERITY_COLOURS = {"Critical": (192, 57, 43), "High": (230, 126, 34),
                    "Medium": (214, 164, 0), "Low": (39, 150, 90)}


class ReportPDF(FPDF):
    def header(self):
        self.set_fill_color(*NAVY)
        self.rect(0, 0, 210, 14, "F")
        self.set_xy(15, 4)
        self.set_font("Helvetica", "B", 10)
        self.set_text_color(255, 255, 255)
        self.cell(0, 6, "BankOpsAI  |  Incident Investigation Report")
        self.set_text_color(0, 0, 0)
        self.set_y(22)

    def footer(self):
        self.set_y(-12)
        self.set_font("Helvetica", "", 8)
        self.set_text_color(*GREY)
        self.cell(0, 6, "Generated by BankOpsAI from synthetic data.")
        self.set_x(-30)
        self.cell(15, 6, f"Page {self.page_no()}/{{nb}}", align="R")
        self.set_text_color(0, 0, 0)


def build_pdf(item: dict, jira: dict | None = None) -> bytes:
    """Formatted PDF of a report, built from the saved result and, if known, the Jira ticket."""
    result = item["result"]
    report, draft = result["report"], result["jira"]

    def clean(text) -> str:  # the built-in PDF fonts only cover Latin-1
        text = str(text)
        for old, new in (("\u2013", "-"), ("\u2014", "-"), ("\u2192", "->"), ("\u2018", "'"),
                         ("\u2019", "'"), ("\u201c", '"'), ("\u201d", '"')):
            text = text.replace(old, new)
        return text.encode("latin-1", "replace").decode("latin-1")

    pdf = ReportPDF()
    pdf.alias_nb_pages()
    pdf.set_margins(15, 20, 15)
    pdf.set_auto_page_break(auto=True, margin=18)
    pdf.add_page()
    width = pdf.w - pdf.l_margin - pdf.r_margin

    def text(value, size=10, style="", font="Helvetica", colour=(0, 0, 0), gap=5, indent=0,
             fill=False):
        pdf.set_font(font, style, size)
        pdf.set_text_color(*colour)
        pdf.set_x(pdf.l_margin + indent)
        pdf.multi_cell(width - indent, gap, clean(value), align="L", fill=fill,
                       new_x="LMARGIN", new_y="NEXT")
        pdf.set_text_color(0, 0, 0)

    def heading(title):
        pdf.ln(4)
        text(title, 12, "B", colour=NAVY, gap=7)
        pdf.set_draw_color(*NAVY)
        pdf.line(pdf.l_margin, pdf.get_y(), pdf.l_margin + width, pdf.get_y())
        pdf.ln(2)

    def bullets(items):
        for value in items:
            y = pdf.get_y()
            pdf.set_fill_color(*NAVY)
            pdf.ellipse(pdf.l_margin + 1.5, y + 2, 1.4, 1.4, "F")
            text(value, indent=6)
            pdf.ln(1)

    text(report["title"], 17, "B", colour=NAVY, gap=8)
    pdf.ln(3)

    # Summary cards: severity, status, investigation id and creation time
    status = item["status"].replace("_", " ").capitalize()
    if item["status"] == "ticketed":
        status = f"Approved ({result['jira_key']})"
    created = (item.get("created") or "")[:16].replace("T", " ")
    cards = [("SEVERITY", report["severity"]), ("STATUS", status),
             ("INVESTIGATION", item["id"]), ("CREATED (UTC)", created)]
    card_w, top = (width - 9) / 4, pdf.get_y()
    for i, (label, value) in enumerate(cards):
        x = pdf.l_margin + i * (card_w + 3)
        colour = SEVERITY_COLOURS.get(value, NAVY) if label == "SEVERITY" else NAVY
        pdf.set_fill_color(*LIGHT)
        pdf.rect(x, top, card_w, 15, "F")
        pdf.set_fill_color(*colour)
        pdf.rect(x, top, 1.5, 15, "F")
        pdf.set_xy(x + 4, top + 2)
        pdf.set_font("Helvetica", "", 7)
        pdf.set_text_color(*GREY)
        pdf.cell(card_w - 5, 4, label)
        pdf.set_xy(x + 4, top + 7)
        pdf.set_font("Helvetica", "B", 10)
        pdf.set_text_color(*colour)
        pdf.cell(card_w - 5, 6, clean(value))
    pdf.set_text_color(0, 0, 0)
    pdf.set_y(top + 17)

    heading("Summary")
    text(report["summary"], gap=5.5)

    heading("Root-cause hypotheses")
    for i, h in enumerate(report["hypotheses"], 1):
        pdf.set_fill_color(*LIGHT)
        text(f"{i}. {h['cause']}", 10.5, "B", gap=6, fill=True)
        text(f"Confidence: {h['confidence']}", 9, "B", colour=GREY, fill=True)
        text(h["reasoning"], fill=True, gap=5.5)
        text("Evidence: " + ", ".join(h["evidence"]), 8.5, font="Courier", colour=GREY,
             fill=True)
        pdf.ln(3)
    for title, key in (("Findings", "findings"), ("Recommended actions", "recommendations"),
                       ("Information gaps", "information_gaps")):
        if report[key]:
            heading(title)
            bullets(report[key])

    if jira:
        def when(value):
            return (value or "")[:16].replace("T", " ") or "-"

        asof = datetime.now(UTC).strftime("%Y-%m-%d %H:%M")
        heading(f"Jira ticket {jira['key']} (as of {asof} UTC)")
        fields = (
            ("Status", jira.get("status") or "-"),
            ("Assignee", jira.get("assignee") or "Unassigned"),
            ("Reporter", jira.get("reporter") or "-"),
            ("Priority", jira.get("priority") or "-"),
            ("Resolution", jira.get("resolution") or "Unresolved"),
            ("Created", when(jira.get("created"))),
            ("Updated", when(jira.get("updated"))),
            ("Due date", jira.get("due") or "-"))
        for label, value in fields:
            pdf.set_font("Helvetica", "B", 10)
            pdf.cell(32, 6, label)
            text(value, gap=6, indent=32)
    heading("Jira ticket draft")
    pdf.set_fill_color(*LIGHT)
    text(draft["summary"], 10, "B", gap=6, fill=True)
    text(draft["description"], 9, gap=5, fill=True)
    return bytes(pdf.output())


def finish_decision(message: str):
    """Remember the outcome, reset the approvals table selection and reload."""
    st.session_state.flash = message
    st.session_state.approvals_n = st.session_state.get("approvals_n", 0) + 1
    st.rerun()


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


def show_details(item: dict) -> dict | None:
    """One-row table for the selected report: approval status plus the live Jira fields."""
    def when(value):
        return (value or "")[:16].replace("T", " ") or "-"

    decision = next((e["ts"] for e in item["audit"] if e["action"] in ("approved", "rejected")), "")
    row = {"Status": STATUS_NAMES.get(item["status"], item["status"].replace("_", " ").title()),
           "Decided": when(decision)}
    key = (item.get("result") or {}).get("jira_key")
    if item["status"] == "ticketed" and key:
        st.button("Refresh from Jira", key=f"jira_refresh_{item['id']}")
    info = jira_map().get(key) if item["status"] == "ticketed" and key else None
    if info:
        row |= {
            "Jira": key,
            "Assignee": info.get("assignee") or "Unassigned",
            "Reporter": info.get("reporter") or "-",
            "Priority": info.get("priority") or "-",
            "Jira status": info.get("status") or "-",
            "Resolution": info.get("resolution") or "Unresolved",
            "Created": when(info.get("created")),
            "Updated": when(info.get("updated")),
            "Due date": info.get("due") or "-"}
    st.dataframe([row], use_container_width=True, hide_index=True)
    if info:
        link = f"[Open {key} in Jira]({info['url']})  |  " if info.get("url") else ""
        st.caption(f"{link}Read live from Jira.")
    elif item["status"] == "ticketed":
        st.caption("Jira status is not available right now.")
    return {**info, "key": key} if info else None


@st.dialog("Report PDF", width="large")
def show_pdf(pdf: bytes) -> None:
    """Show the PDF in a pop-up instead of leaving the app."""
    b64 = base64.b64encode(pdf).decode()
    components.html(f'<iframe src="data:application/pdf;base64,{b64}" width="100%" '
                    f'height="650" style="border:0"></iframe>', height=660)


def show_report(item: dict, can_decide: bool = False, details: bool = False):
    jira_info = show_details(item) if details else None
    result = item["result"]
    report, draft = result["report"], result["jira"]
    if result["mode"]["llm"] == "stub":
        st.warning("Offline stub mode: results come from rules and runbook matching, not an LLM.")
    pdf = build_pdf(item, jira_info)
    left, right, _ = st.columns([1, 1, 4])
    if left.button("View PDF", key=f"view_{item['id']}"):
        show_pdf(pdf)
    right.download_button("Download PDF", pdf, file_name=f"report_{item['id']}.pdf",
                          mime="application/pdf", key=f"pdf_{item['id']}")
    st.subheader(report["title"])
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
    if item["status"] == "awaiting_approval" and can_decide:
        imported = next((e["detail"].get("key") for e in item["audit"]
                         if e["action"] == "imported"), "")
        if imported:
            st.info(f"Imported from Jira ticket {imported}. Approving adds this report to that "
                    "ticket as a comment. Clear the box to create a new ticket instead.")
        key = st.text_input("Existing issue key (leave empty to create a new ticket)",
                            value=imported or "", key=f"existing_key_{item['id']}")
        yes, no = st.columns(2)
        if yes.button("Approve", type="primary", use_container_width=True):
            out = call("POST", f"/investigations/{item['id']}/decision",
                       wait="Updating Jira, please wait...",
                       json={"approve": True, "existing_issue_key": key or None})
            finish_decision(f"Approved. Jira updated: {out['jira_key']}")
        if no.button("Reject", use_container_width=True):
            call("POST", f"/investigations/{item['id']}/decision", wait="Saving...",
                 json={"approve": False})
            finish_decision("Rejected. Nothing was sent to Jira.")
    elif item["status"] == "awaiting_approval":
        st.info("Waiting for approval. Open the Approvals page to decide.")
    elif item["status"] == "ticketed":
        st.success(f"Approved{decided_at(item, 'approved')}. Jira updated: {result['jira_key']}")
    elif item["status"] == "rejected":
        st.info(f"Rejected{decided_at(item, 'rejected')}. Nothing was sent to Jira.")