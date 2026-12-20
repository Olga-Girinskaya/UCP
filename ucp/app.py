"""Точка входа UCP — навигация и подключение модулей."""

from __future__ import annotations

import streamlit as st

from modules import checklist_postman

ACTIVE_PAGE = "1. Чек-листы, Postman и задачи"
APP_TITLE_CSS = """
<style>
.st-key-app_title h1 {
  text-align: center;
}
</style>
"""
DISABLED_PAGES = (
    "2. Разбор логов",
    "3. Allure Отчеты",
    "4. Автотесты",
    "5. БД Инспектор",
)


def main() -> None:
    st.set_page_config(
        page_title="QA-ассистент",
        page_icon=":material/checklist:",
        layout="wide",
        initial_sidebar_state="expanded",
    )

    with st.sidebar:
        st.radio("Разделы", [ACTIVE_PAGE], key="active_section")
        st.caption("Временно отключены")
        for page_name in DISABLED_PAGES:
            st.button(
                page_name,
                key=f"disabled_{page_name}",
                disabled=True,
                width="stretch",
            )

    with st.container(border=True):
        st.html(APP_TITLE_CSS)
        with st.container(key="app_title"):
            st.title("QA-ассистент для тестирования")
        checklist_postman.render()


if __name__ == "__main__":
    main()
