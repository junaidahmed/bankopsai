"""Streamlit front end. Talks to the API only. Run it with: streamlit run ui/app.py"""
import os

import page_approvals
import page_dashboard
import page_inquiry
import page_investigate
import streamlit as st

st.set_page_config(page_title="BankOpsAI", page_icon="🏦", layout="wide")
st.title("🏦 BankOpsAI")
st.caption("Incident investigation on synthetic data. A human approves every Jira action.")
if password := os.getenv("UI_PASSWORD"):  # set this on any public deployment
    if st.text_input("Demo password", type="password") != password:
        st.stop()

PAGES = {
    "Dashboard": page_dashboard.render,
    "Investigate": page_investigate.render,
    "Approvals": page_approvals.render,
    "Inquiry": page_inquiry.render,
}
if goto := st.session_state.pop("goto", None):  # a page asked to open another page
    st.session_state.page = goto
PAGES[st.sidebar.radio("Menu", list(PAGES), key="page")]()
