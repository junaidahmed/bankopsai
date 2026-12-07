"""Help chatbot in a pop-up. Open it from the button in the sidebar."""
import streamlit as st
from shared import try_call

EXAMPLES = ["How do I start an investigation?", "What is waiting for approval?",
            "How do I upload a log file?"]


def ask(question: str, history: list[dict]) -> str:
    data, error = try_call("POST", "/assistant", json={"question": question,
                                                       "history": history[-6:]})
    return data["answer"] if data else f"Sorry, I could not answer. {error}"


@st.dialog("Ask BankOpsAI", width="large")
def chat():
    st.caption("I can explain the app and answer questions about your investigations. "
               "I can only read: approvals stay with you.")
    history = st.session_state.setdefault("chat", [])
    box = st.container(height=380)
    with box:
        if not history:
            st.info("Try one of these, or type your own question below.")
        for turn in history:
            with st.chat_message(turn["role"]):
                st.markdown(turn["content"])
    question = None
    if not history:
        cols = st.columns(len(EXAMPLES))
        for col, example in zip(cols, EXAMPLES, strict=True):
            if col.button(example, key=f"ex_{example}", width="stretch"):
                question = example
    question = st.chat_input("Ask about the app or your investigations") or question
    if question:
        with box:
            with st.chat_message("user"):
                st.markdown(question)
            with st.chat_message("assistant"), st.spinner("Thinking..."):
                answer = ask(question, history)
            st.markdown(answer)
        history += [{"role": "user", "content": question},
                    {"role": "assistant", "content": answer}]
        st.rerun(scope="fragment")
    if history and st.button("Clear chat", icon=":material/delete:"):
        history.clear()
        st.rerun(scope="fragment")
