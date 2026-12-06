"""Approvals page: reports waiting for a human decision."""
import streamlit as st
from page_report import show_report
from shared import call, filter_rows, pick_row


def render():
    st.header("Approvals")
    if message := st.session_state.pop("flash", None):
        st.success(message)
    waiting = [r for r in call("GET", "/investigations") if r["status"] == "awaiting_approval"]
    if not waiting:
        st.info("Nothing is waiting for approval.")
    else:
        shown = filter_rows(waiting, "appr", by_status=False)
        st.caption(f"{len(shown)} of {len(waiting)} waiting for approval. "
                   "Select a row to review it.")
        if shown:
            picked = pick_row(
                shown, f"approvals_{st.session_state.get('approvals_n', 0)}_"
                       f"{hash(tuple(r['id'] for r in shown))}",
                ["id", "created", "description", "severity"])
            if picked:
                st.divider()
                show_report(call("GET", f"/investigations/{picked['id']}"), can_decide=True)
        else:
            st.info("No investigations match the filters.")
