"""Подключение к PostgreSQL / ClickHouse и выполнение SQL."""

from __future__ import annotations

import json
import re
from typing import Any

import pandas as pd
import streamlit as st
from streamlit_ace import st_ace

from storage import (
    load_db_profiles,
    load_sql_snippets,
    new_profile_id,
    new_snippet_id,
    save_db_profiles,
    save_sql_snippets,
)

DB_TYPES = ("PostgreSQL", "ClickHouse")
DEFAULT_PORTS = {"PostgreSQL": 5432, "ClickHouse": 8123}
DANGEROUS_SQL = re.compile(r"\b(DROP|DELETE|TRUNCATE)\b", re.IGNORECASE)


def _find_profile(profiles: list[dict[str, Any]], profile_id: str) -> dict[str, Any] | None:
    for profile in profiles:
        if profile.get("id") == profile_id:
            return profile
    return None


def _connect_postgresql(profile: dict[str, Any]):
    import psycopg2

    return psycopg2.connect(
        host=profile["host"],
        port=int(profile["port"]),
        dbname=profile["database"],
        user=profile["user"],
        password=profile.get("password", ""),
        connect_timeout=10,
    )


def _connect_clickhouse(profile: dict[str, Any]):
    import clickhouse_connect

    return clickhouse_connect.get_client(
        host=profile["host"],
        port=int(profile["port"]),
        username=profile["user"],
        password=profile.get("password", ""),
        database=profile["database"],
        connect_timeout=10,
    )


def _test_connection(profile: dict[str, Any]) -> tuple[bool, str]:
    try:
        if profile["db_type"] == "PostgreSQL":
            conn = _connect_postgresql(profile)
            try:
                with conn.cursor() as cur:
                    cur.execute("SELECT 1")
                    cur.fetchone()
            finally:
                conn.close()
            return True, "Соединение с PostgreSQL установлено."
        if profile["db_type"] == "ClickHouse":
            client = _connect_clickhouse(profile)
            client.query("SELECT 1")
            client.close()
            return True, "Соединение с ClickHouse установлено."
        return False, "Неизвестный тип БД."
    except ImportError as exc:
        return False, f"Не установлена библиотека: {exc}"
    except Exception as exc:
        return False, f"Ошибка подключения: {exc}"


def _run_query(profile: dict[str, Any], sql: str) -> pd.DataFrame:
    if profile["db_type"] == "PostgreSQL":
        conn = _connect_postgresql(profile)
        try:
            return pd.read_sql_query(sql, conn)
        finally:
            conn.close()
    if profile["db_type"] == "ClickHouse":
        client = _connect_clickhouse(profile)
        try:
            return client.query_df(sql)
        finally:
            client.close()
    raise ValueError("Неизвестный тип БД.")


def _is_dangerous(sql: str) -> bool:
    return bool(DANGEROUS_SQL.search(sql))


def render() -> None:
    st.subheader("БД Инспектор")

    try:
        profiles = load_db_profiles()
        snippets = load_sql_snippets()
    except (OSError, json.JSONDecodeError) as exc:
        st.error(f"Не удалось загрузить настройки: {exc}")
        return

    if "db_inspector_profile_id" not in st.session_state:
        st.session_state.db_inspector_profile_id = None

    st.markdown("**Профиль подключения**")
    profile_col, form_col = st.columns([1, 2])

    with profile_col:
        if profiles:
            labels = {p["id"]: p.get("name", "Без названия") for p in profiles if p.get("id")}
            options = list(labels.keys())
            default_idx = 0
            if st.session_state.db_inspector_profile_id in options:
                default_idx = options.index(st.session_state.db_inspector_profile_id)
            selected_id = st.selectbox(
                "Сохранённый профиль",
                options=options,
                index=default_idx,
                format_func=lambda pid: f'{labels[pid]} ({_find_profile(profiles, pid).get("db_type", "")})',
            )
            st.session_state.db_inspector_profile_id = selected_id
            if st.button("Удалить профиль", use_container_width=True):
                profiles = [p for p in profiles if p.get("id") != selected_id]
                try:
                    save_db_profiles(profiles)
                    st.session_state.db_inspector_profile_id = None
                    st.success("Профиль удалён.")
                    st.rerun()
                except OSError as exc:
                    st.error(f"Не удалось сохранить: {exc}")
        else:
            st.info("Профилей пока нет. Создайте новый справа.")

    with form_col:
        editing = _find_profile(profiles, st.session_state.db_inspector_profile_id or "")
        with st.form("db_profile_form"):
            name = st.text_input("Название профиля", value=editing.get("name", "") if editing else "")
            db_type = st.selectbox(
                "Тип БД",
                DB_TYPES,
                index=DB_TYPES.index(editing["db_type"]) if editing and editing.get("db_type") in DB_TYPES else 0,
            )
            host = st.text_input("Host", value=editing.get("host", "localhost") if editing else "localhost")
            port = st.number_input(
                "Port",
                min_value=1,
                max_value=65535,
                value=int(editing.get("port", DEFAULT_PORTS[db_type])) if editing else DEFAULT_PORTS[db_type],
            )
            database = st.text_input("Database", value=editing.get("database", "") if editing else "")
            user = st.text_input("User", value=editing.get("user", "") if editing else "")
            password = st.text_input(
                "Password",
                type="password",
                value=editing.get("password", "") if editing else "",
            )
            save_clicked = st.form_submit_button("Сохранить профиль")
            test_clicked = st.form_submit_button("Проверить соединение")

        draft = {
            "id": editing.get("id") if editing else new_profile_id(),
            "name": name.strip(),
            "db_type": db_type,
            "host": host.strip(),
            "port": int(port),
            "database": database.strip(),
            "user": user.strip(),
            "password": password,
        }

        if save_clicked:
            if not draft["name"] or not draft["host"] or not draft["database"] or not draft["user"]:
                st.error("Заполните название, host, database и user.")
            else:
                updated = [p for p in profiles if p.get("id") != draft["id"]]
                updated.append(draft)
                try:
                    save_db_profiles(updated)
                    st.session_state.db_inspector_profile_id = draft["id"]
                    st.success("Профиль сохранён.")
                    st.rerun()
                except OSError as exc:
                    st.error(f"Не удалось сохранить профиль: {exc}")

        if test_clicked:
            ok, message = _test_connection(draft)
            if ok:
                st.success(message)
            else:
                st.error(message)

    active = _find_profile(profiles, st.session_state.db_inspector_profile_id or "")
    if not active:
        st.warning("Выберите или создайте профиль подключения.")
        return

    st.markdown("---")
    st.markdown("**SQL-запрос**")

    snippet_titles = {s["id"]: s.get("title", "Шаблон") for s in snippets if s.get("id")}
    default_sql = "SELECT 1 AS ok;"
    if snippet_titles:
        snip_choice = st.selectbox(
            "SQL-шаблон",
            options=["— не выбран —", *snippet_titles.keys()],
            format_func=lambda sid: "— не выбран —" if sid == "— не выбран —" else snippet_titles[sid],
        )
        if snip_choice != "— не выбран —":
            for s in snippets:
                if s.get("id") == snip_choice:
                    default_sql = s.get("sql", default_sql)
                    break

    sql_text = st_ace(
        value=default_sql,
        language="sql",
        theme="monokai",
        font_size=14,
        height=280,
        key=f"sql_ace_{snip_choice if snippet_titles else 'default'}",
        auto_update=True,
    )

    snip_col1, snip_col2 = st.columns(2)
    with snip_col1:
        snippet_title = st.text_input("Название шаблона", placeholder="Проверить последнего юзера")
    with snip_col2:
        if st.button("Сохранить SQL-шаблон", use_container_width=True):
            title = snippet_title.strip()
            if not title:
                st.error("Укажите название шаблона.")
            elif not sql_text or not str(sql_text).strip():
                st.error("SQL пустой.")
            else:
                snippets.append(
                    {
                        "id": new_snippet_id(),
                        "title": title,
                        "sql": str(sql_text).strip(),
                    }
                )
                try:
                    save_sql_snippets(snippets)
                    st.success("Шаблон сохранён.")
                    st.rerun()
                except OSError as exc:
                    st.error(f"Не удалось сохранить шаблон: {exc}")

    dangerous = _is_dangerous(str(sql_text or ""))
    confirm_danger = False
    if dangerous:
        st.warning("В запросе обнаружены DROP, DELETE или TRUNCATE. Выполняйте только осознанно.")
        confirm_danger = st.checkbox("Подтверждаю выполнение опасного запроса")

    run_blocked = dangerous and not confirm_danger
    if st.button("▶ Выполнить запрос", use_container_width=True, disabled=run_blocked):
        query = str(sql_text or "").strip()
        if not query:
            st.error("Введите SQL-запрос.")
        else:
            try:
                with st.spinner("Выполняется запрос..."):
                    df = _run_query(active, query)
                st.success(f"Строк: {len(df)}, столбцов: {len(df.columns)}")
                st.dataframe(df, use_container_width=True, hide_index=True)

                csv_bytes = df.to_csv(index=False).encode("utf-8-sig")
                json_bytes = df.to_json(orient="records", force_ascii=False, indent=2).encode("utf-8")
                dl1, dl2 = st.columns(2)
                with dl1:
                    st.download_button(
                        "Скачать CSV",
                        data=csv_bytes,
                        file_name="query_result.csv",
                        mime="text/csv",
                        use_container_width=True,
                    )
                with dl2:
                    st.download_button(
                        "Скачать JSON",
                        data=json_bytes,
                        file_name="query_result.json",
                        mime="application/json",
                        use_container_width=True,
                    )
            except Exception as exc:
                st.error(f"Ошибка выполнения запроса: {exc}")