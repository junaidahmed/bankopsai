"""Inquiry page: every investigation, with its report and live Jira status."""
import streamlit as st
from page_report import show_report
from shared import call, filter_rows, jira_map, pick_row, progress_lines


def render():
    st.header("Inquiry")
    rows = call("GET", "/investigations")
    if not rows:
        st.info("No investigations yet.")
    else:
        jira = jira_map()
        for r in rows:
            info = jira.get(r.get("jira_key") or "")
            r["jira"] = r.get("jira_key") or ""
            r["jira_status"] = info["status"] if info else ""
            r["assignee"] = (info["assignee"] or "Unassigned") if info else ""
        shown = filter_rows(rows, "rep")
        st.caption(f"{len(shown)} of {len(rows)} investigations. Select a row to read its report.")
        if shown:
            # The key changes with the filtered list, so a selection never moves to another row.
            picked = pick_row(shown, f"reports_{hash(tuple(r['id'] for r in shown))}",
                              ["id", "created", "description", "severity"])
            if picked:
                st.divider()
                item = call("GET", f"/investigations/{picked['id']}")
                if item["result"]:
                    show_report(item, details=True)
                elif item["status"] == "failed":
                    st.error("This investigation failed. The reason is below.")
                    for text_line in progress_lines(item["audit"]):
                        st.text(text_line)
                elif item["status"] == "inbox":
                    st.info("Imported from Jira. Start or dismiss it on the Investigate page.")
                elif item["status"] == "dismissed":
                    why = next((e["detail"].get("reason") for e in item["audit"]
                                if e["action"] == "dismissed"), "")
                    st.info("Dismissed. No investigation was run for this ticket."
                            + (f" Reason: {why}" if why else ""))
                    sent = next((e["detail"] for e in item["audit"]
                                 if e["action"] == "jira_updated"), None)
                    if sent and sent.get("updated"):
                        st.caption(f"Jira ticket {sent['key']} was commented and closed as "
                                   f"{sent['status']}.")
                    elif sent:
                        st.caption(f"Jira ticket {sent['key']} was not fully updated: "
                                   f"{sent.get('error')}")
                else:
                    st.info(f"No report yet. Status: {item['status']}.")
        else:
            st.info("No investigations match the filters.")