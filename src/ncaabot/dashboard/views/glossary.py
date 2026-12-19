"""Searchable glossary, built from the same definitions the cards use."""

from __future__ import annotations

import streamlit as st

from ncaabot.dashboard.explanations import EXPLANATIONS, Explanation


def matches(text: str) -> list[Explanation]:
    text = text.strip().lower()
    found = [e for e in EXPLANATIONS.values() if text in f"{e.title} {e.what}".lower()]
    return sorted(found, key=lambda e: e.title)


def page_glossary() -> None:
    st.title("Glossary")
    found = matches(st.text_input("Search terms"))
    if not found:
        st.info("No matching term.")
    for e in found:
        with st.expander(e.title):
            st.markdown(e.what)
            for label, text in (
                ("Why it matters", e.why),
                ("How it is calculated", e.how),
                ("How to read it", e.interpret),
                ("Technical", e.technical),
            ):
                if text:
                    st.markdown(f"**{label}.** {text}")
