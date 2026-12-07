"""Streamlit front end. Talks to the API only. Run it with: streamlit run ui/app.py"""
import os
from pathlib import Path

import assistant
import page_approvals
import page_dashboard
import page_inquiry
import page_investigate
import streamlit as st

st.set_page_config(page_title="BankOpsAI", page_icon="🏦", layout="wide")
st.html(f"<style>{(Path(__file__).parent / 'stylesheet' / 'style.css').read_text()}</style>"
        '<div class="bo-hero"><div class="bo-name">🏦 Bank<span>Ops</span>AI</div>'
        '<div class="bo-tag">Incident investigation on synthetic data. '
        "A human approves every Jira action.</div></div>")
if password := os.getenv("UI_PASSWORD"):  # set this on any public deployment
    if st.text_input("Demo password", type="password") != password:
        st.stop()

PAGES = {  # in the order of the work: investigate, approve, look back, then the totals
    "Investigate": page_investigate.render,
    "Approvals": page_approvals.render,
    "Inquiry": page_inquiry.render,
    "Dashboard": page_dashboard.render,
}
if goto := st.session_state.pop("goto", None):  # a page asked to open another page
    st.session_state.page = goto
ICONS = {"Investigate": ":material/search:", "Approvals": ":material/fact_check:",
         "Inquiry": ":material/history:", "Dashboard": ":material/monitoring:"}
PAGES[st.sidebar.radio("Menu", list(PAGES), key="page", label_visibility="collapsed",
                       format_func=lambda p: f"{ICONS[p]} {p}")]()
if st.button("Ask assistant", icon=":material/smart_toy:", key="bo_assist"):
    assistant.chat()
