"""Investigate page: three tabs (Jira, Upload, Sample Data), then watch the agents."""
import csv
import json
import re
import time

import streamlit as st
from shared import (
    SCENARIOS,
    STATUS_NAMES,
    call,
    column_labels,
    pick_row,
    progress_lines,
    try_call,
    wait_html,
)

LOG_TYPES = ["log", "txt", "json", "csv"]
WATCH_SECONDS = 30


@st.fragment(run_every=WATCH_SECONDS)
def jira_watcher():
    """Ask the API to look at Jira and redraw the page when the number of new tickets changes."""
    if time.monotonic() - st.session_state.get("last_sync", 0) >= WATCH_SECONDS - 1:
        try_call("POST", "/jira/sync")  # not on every redraw, so Jira is not asked too often
        st.session_state.last_sync = time.monotonic()
    rows, _ = try_call("GET", "/investigations")
    count = sum(r["status"] == "inbox" for r in rows or [])
    seen = st.session_state.get("inbox_seen", count)
    st.session_state.inbox_seen = count
    if count != seen:
        st.rerun()


def lock(action: str):
    """Button callback: runs before the page redraws, so every button is disabled at once."""
    st.session_state.busy = action


def jira_inbox(busy) -> dict | None:
    """Tickets that people created in Jira. Returns the one that is selected, if any."""
    jira_watcher()
    if st.button("Check Jira now", disabled=bool(busy)):
        out, error = try_call("POST", "/jira/sync")
        if out is None:
            st.error(f"Could not check Jira: {error}")
        else:
            st.success(f"{out['imported']} new ticket(s) imported.")
    # New tickets, plus tickets whose run failed because the model service or key broke.
    # They stay here so they can be run again.
    inbox = [dict(r, jira=r.get("imported_key") or "",
                  state="Failed, run again" if r["status"] == "failed" else "New")
             for r in call("GET", "/investigations")
             if r["status"] == "inbox" or (r["status"] == "failed" and r.get("imported_key")
                                           and r.get("failure_kind") == "service")]
    if not inbox:
        st.info("No new tickets from Jira.")
        return None
    n = st.session_state.get("inbox_n", 0)
    return pick_row(inbox, f"inbox_{n}_{hash(tuple(r['id'] for r in inbox))}",
                    ["jira", "created", "state", "description"])


def progress(item):
    with st.status(f"Investigation {item['id']}: {item['status']}",
                   expanded=item["status"] in ("running", "failed")):
        for line in progress_lines(item["audit"]):
            st.text(line)
    if item["status"] == "awaiting_approval":
        st.success("The report is ready. Open Approvals in the menu to decide.")
    elif item["result"]:
        st.info("This investigation is finished. Its report is under Inquiry.")


@st.fragment(run_every=1.5)
def live_progress(iid):
    """Redraws only this box while a run is going, so no old page is left faded behind."""
    item = call("GET", f"/investigations/{iid}")
    if item["status"] != "running":
        st.rerun()  # full redraw: the form comes back and the result is shown
    progress(item)


def start_new(description: str, files: dict, tab: str, preview: dict | None = None):
    """Start an investigation from an upload or a sample, then show its progress."""
    st.session_state.current_tab = tab
    st.session_state.current = call(
        "POST", "/investigations", wait="Starting the investigation...",
        data={"description": description, "source": "sample" if tab == "sample" else "upload",
              "preview": json.dumps(preview or {})},
        files=files)["id"]
    st.rerun()


def problem(message: str):
    st.session_state.problem = message
    st.rerun()


def jira_tab(busy):
    """New Jira tickets: start (or re-run) an investigation, or dismiss the ticket."""
    ticket = jira_inbox(busy)
    if not ticket:
        return None
    retry = ticket["status"] == "failed"
    reason = st.text_input("Reason for dismissing (required to dismiss this ticket)",
                           key=f"dismiss_reason_{ticket['id']}")
    update_jira = st.checkbox(
        "Also comment on the Jira ticket and close it", value=True,
        key=f"update_jira_{ticket['id']}", disabled=bool(busy),
        help="Adds your reason as a comment, then moves the ticket to a closed status.")
    close_as = None
    if update_jira:
        offer, _ = try_call("GET", f"/investigations/{ticket['id']}/jira/options")
        names = (offer or {}).get("options") or []
        if names:
            close_as = st.selectbox(
                "Close the ticket as", names, disabled=bool(busy),
                index=names.index(offer["default"]) if offer.get("default") in names else 0,
                key=f"close_as_{ticket['id']}_{hash(tuple(names))}")
        else:
            st.caption("Jira did not offer a closing status. The ticket will only get the comment.")
    with st.container(horizontal=True):  # buttons sit side by side with a small gap
        st.button("Re-investigate" if retry else "Start investigation", type="primary",
                  disabled=bool(busy), on_click=lock, args=("start_jira",), key="go_jira")
        st.button("Dismiss ticket", disabled=bool(busy), on_click=lock, args=("dismiss",))
    if busy == "start_jira":
        call("POST", f"/investigations/{ticket['id']}/{'retry' if retry else 'start'}",
             wait="Starting the investigation...")
        st.session_state.current = ticket["id"]
        st.session_state.current_tab = "jira"
        st.session_state.inbox_n = st.session_state.get("inbox_n", 0) + 1
        st.rerun()
    if busy == "dismiss":
        if len(reason.strip()) < 3:
            problem("Write a reason before dismissing this ticket.")
        out = call("POST", f"/investigations/{ticket['id']}/dismiss",
                   wait="Dismissing the ticket...",
                   json={"reason": reason, "update_jira": update_jira, "status": close_as})
        st.session_state.inbox_n = st.session_state.get("inbox_n", 0) + 1
        note = f"Dismissed ticket {ticket['jira']}. Reason: {reason.strip()}"
        jira = out.get("jira", {})
        if jira.get("updated"):
            st.session_state.flash = f"{note} Jira ticket closed as {jira.get('status')}."
        elif update_jira:
            st.session_state.flash = ""
            st.session_state.warn = (f"{note} Dismissed here, but Jira was not fully "
                                     f"updated: {jira.get('error')}")
        else:
            st.session_state.flash = note
        st.rerun()
    return ticket


MAX_RECORDS = 1000


LOG_LINE = re.compile(
    r"^(?P<time>\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d(?:[.,]\d+)?Z?)\s+\[?(?P<level>[A-Za-z]{3,8})\]?"
    r"[\s:-]+(?P<message>.*)$")


def records_of(name: str, text: str) -> tuple[str, list[str], list[dict]]:
    """Split an upload into records, one column per field.
    CSV: the header names the columns. Text logs: time, level and message when the line has them.
    Every record keeps its original text in `_raw`, so the file can be rebuilt from a selection."""
    lines = text.splitlines()
    csv_file = name.lower().endswith(".csv") and bool(lines)
    header = lines.pop(0) if csv_file else ""
    fields = next(csv.reader([header])) if csv_file else ["time", "level", "message"]
    out = []
    for n, line in enumerate(lines, start=2 if csv_file else 1):
        if not line.strip():
            continue
        if csv_file:
            cells = next(csv.reader([line]))
            cells = cells[:len(fields) - 1] + [",".join(cells[len(fields) - 1:])]
            row = dict(zip(fields, cells + [""] * (len(fields) - len(cells)), strict=False))
        elif match := LOG_LINE.match(line):
            row = match.groupdict()
        else:
            row = {"message": line}
        out.append({"line": n, **row, "_raw": line})
    return header, ["line", *fields], out


def headline(name: str, rows: list[dict]) -> dict:
    """The record that best stands for the upload: its first error, else its first record.
    Returned as readable fields (time, level, message), the same way Jira tickets are listed."""
    def failed(row: dict) -> bool:
        return (str(row.get("level", "")).upper() in ("ERROR", "FATAL", "CRITICAL")
                or "error" in str(row.get("message", "")).lower())

    row = next((r for r in rows if failed(r)), rows[0] if rows else {})
    message = str(row.get("message") or row.get("_raw") or "").strip()
    if row.get("service"):
        message = f"[{row['service']}] {message}"
    return {"time": str(row.get("time") or row.get("timestamp") or ""),
            "level": str(row.get("level") or ""),
            "message": message[:300] or f"Investigate the log file {name}"}


def upload_tab(busy):
    """Your own incident: a log file, or an earlier upload run again."""
    upload = st.file_uploader("Logs", type=LOG_TYPES, key="upload_logs")
    chosen, picked_rows, header = [], [], ""
    if upload:
        text = upload.getvalue().decode("utf-8", errors="replace")
        header, columns, records = records_of(upload.name, text)
        # Records that were investigated before are listed under Earlier uploads, not here.
        done, _ = try_call("GET", "/uploads/seen", params={"file": upload.name})
        seen = set((done or {}).get("lines", []))
        records = [r for r in records if r["_raw"] not in seen]
        shown = records[:MAX_RECORDS]
        if shown:
            st.caption(f"{len(records)} records not investigated yet. Tick the ones to "
                       "investigate. Tick none to use all of them."
                       + (f" Showing the first {MAX_RECORDS}." if len(records) > MAX_RECORDS
                          else ""))
            table = st.dataframe(shown, hide_index=True, use_container_width=True,
                                 column_order=columns, column_config=column_labels(columns),
                                 on_select="rerun", selection_mode="multi-row",
                                 key=f"records_{upload.file_id}_{len(shown)}")
            picked_rows = [shown[i] for i in table.selection.rows if i < len(shown)]
            chosen = [r["_raw"] for r in picked_rows]
        else:
            st.info("Every record in this file was already investigated. "
                    "Run one again from Earlier uploads below.")
    if message := st.session_state.pop("upload_problem", None):
        st.error(message)
    st.button("Start investigation", type="primary", disabled=bool(busy), on_click=lock,
              args=("start_upload",), key="go_upload")
    if busy == "start_upload":
        if not upload or not records:
            st.session_state.upload_problem = ("Add a log file." if not upload else
                                                "There is nothing new in this file to investigate.")
            st.rerun()
        preview = headline(upload.name, picked_rows or records)
        description = preview["message"]
        lines = chosen or [r["_raw"] for r in records]
        body = "\n".join(([header] if header else []) + lines) + "\n"
        start_new(description, {"logs": (upload.name, body.encode("utf-8"))}, "upload", preview)

    # One line per file, records picked and description, newest run first, so running one
    # again does not add another line to this list. A run that reached approval lives on the
    # Approvals page, so only the ones that failed stay here.
    earlier, runs = {}, {}
    for r in call("GET", "/investigations"):
        if (r.get("source") == "upload" and not r.get("imported_key") and r.get("has_input")
                and r["status"] not in ("inbox", "dismissed")):
            key = (r.get("file"), r["description"], r.get("digest"))
            runs[key] = runs.get(key, 0) + 1
            earlier.setdefault(key, dict(r, state=r["status"],
                                         status=STATUS_NAMES.get(r["status"], r["status"])))
    earlier = [dict(r, runs=runs[k], records=r.get("records") or "",
                    time=(r.get("preview") or {}).get("time", ""),
                    level=(r.get("preview") or {}).get("level", ""),
                    message=(r.get("preview") or {}).get("message") or r["description"])
               for k, r in earlier.items() if r["state"] == "failed"]
    if earlier:
        st.divider()
        st.markdown("##### Earlier uploads")
        st.caption("Tick one to run it again with the same description and log.")
        n = st.session_state.get("again_n", 0)
        picked = pick_row(earlier, f"earlier_{n}_{hash(tuple(r['id'] for r in earlier))}",
                          ["created", "file", "records", "time", "level", "message", "status",
                           "runs"])
        if st.button("Run again", disabled=bool(busy) or not picked, key="go_again"):
            if picked["state"] == "failed":  # a failed run is tried again in place
                call("POST", f"/investigations/{picked['id']}/retry",
                     wait="Starting the investigation...")
                st.session_state.current = picked["id"]
            else:
                st.session_state.current = call(
                    "POST", f"/investigations/{picked['id']}/again",
                    wait="Starting the investigation...")["id"]
            st.session_state.current_tab = "upload"
            st.session_state.again_n = n + 1
            st.rerun()


def sample_tab(busy):
    """A ready-made incident from data/scenarios."""
    samples = sorted(p.name for p in SCENARIOS.glob("*") if p.is_dir())
    if not samples:
        st.info("No sample incidents found.")
        return
    choice = st.selectbox("Load a sample incident", samples)
    folder = SCENARIOS / choice
    description = st.text_area("Incident description", (folder / "description.txt").read_text(),
                               key=f"sample_description_{choice}")
    st.button("Start investigation", type="primary", disabled=bool(busy), on_click=lock,
              args=("start_sample",), key="go_sample")
    if busy == "start_sample":
        if len(description.strip()) < 5:
            problem("Add a description.")
        start_new(description, {
            "logs": ("app.log", (folder / "app.log").read_bytes()),
            "sentry_file": ("sentry.json", (folder / "sentry.json").read_bytes()),
        }, "sample")


def render():
    st.header("Investigate")
    busy = st.session_state.pop("busy", None)  # set by the button that was just clicked
    item = None
    if iid := st.session_state.get("current"):
        item = call("GET", f"/investigations/{iid}")
        if item["status"] == "running":
            busy = busy or "running"  # every button stays disabled meanwhile
    if message := st.session_state.pop("flash", None):
        st.success(message)
    if message := st.session_state.pop("warn", None):
        st.warning(message)
    if message := st.session_state.pop("problem", None):
        st.error(message)

    # The progress box lives inside the tab that started the run, so it goes away
    # when you open another tab.
    owner = st.session_state.get("current_tab")
    running = bool(item) and item["status"] == "running"
    if running:
        # The page stays visible but dimmed, with a wait screen on top, until the run ends
        st.markdown(wait_html("Investigating... the agents are working. This takes a minute."),
                    unsafe_allow_html=True)

    def details(shown):
        if shown:
            if shown["status"] == "running":
                live_progress(shown["id"])
            else:
                progress(shown)

    labels = {"jira": "Jira", "upload": "Upload", "sample": "Sample Data"}
    jira_page, upload_page, sample_page = st.tabs(
        list(labels.values()), default=labels.get(owner), key="investigate_tabs")
    with jira_page:
        ticket = jira_tab(busy)
        shown = item if owner == "jira" else None
        if ticket and ticket["status"] == "failed" and not (shown and shown["id"] == ticket["id"]):
            shown = call("GET", f"/investigations/{ticket['id']}")  # show why it failed
        details(shown)
    with upload_page:
        upload_tab(busy)
        details(item if owner == "upload" else None)
    with sample_page:
        sample_tab(busy)
        details(item if owner == "sample" else None)