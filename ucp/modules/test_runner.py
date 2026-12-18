"""Редактор автотестов и запуск pytest с записью истории в JSON."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import streamlit as st
from streamlit_ace import st_ace

from storage import append_test_run, load_test_runs

UCP_ROOT = Path(__file__).resolve().parent.parent
TESTS_WORKSPACE = UCP_ROOT / "tests_workspace"
ALLURE_RESULTS = UCP_ROOT / "allure-results"
DEFAULT_SAMPLE = TESTS_WORKSPACE / "test_sample_api.py"

DEFAULT_SAMPLE_SOURCE = '''"""Пример API-теста для UCP."""

import allure
import requests


@allure.title("Пример GET-запроса к httpbin")
def test_sample_get_httpbin():
    response = requests.get("https://httpbin.org/get", timeout=15)
    assert response.status_code == 200
'''


def _ensure_workspace() -> None:
    TESTS_WORKSPACE.mkdir(parents=True, exist_ok=True)
    if not DEFAULT_SAMPLE.exists():
        try:
            DEFAULT_SAMPLE.write_text(DEFAULT_SAMPLE_SOURCE, encoding="utf-8")
        except OSError as exc:
            st.error(f"Не удалось создать шаблон test_sample_api.py: {exc}")


def _list_py_files() -> list[Path]:
    _ensure_workspace()
    return sorted(TESTS_WORKSPACE.glob("*.py"), key=lambda p: p.name.lower())


def _read_file(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _write_file(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")


def _clear_allure_results() -> None:
    ALLURE_RESULTS.mkdir(parents=True, exist_ok=True)
    for entry in ALLURE_RESULTS.iterdir():
        try:
            if entry.is_file():
                entry.unlink()
            elif entry.is_dir():
                shutil.rmtree(entry)
        except OSError:
            continue


def _parse_pytest_summary(output: str) -> dict[str, int | float | str]:
    passed = 0
    failed = 0
    errors = 0
    duration_sec = 0.0

    passed_matches = re.findall(r"(\d+)\s+passed", output)
    failed_matches = re.findall(r"(\d+)\s+failed", output)
    error_matches = re.findall(r"(\d+)\s+error", output)
    duration_match = re.search(r"in\s+([\d.]+)s", output)

    if passed_matches:
        passed = int(passed_matches[-1])
    if failed_matches:
        failed = int(failed_matches[-1])
    if error_matches:
        errors = int(error_matches[-1])
    if duration_match:
        duration_sec = float(duration_match.group(1))

    failed_total = failed + errors
    if failed_total > 0:
        status = "failed"
    elif passed > 0:
        status = "passed"
    elif "no tests ran" in output.lower():
        status = "no tests"
    else:
        status = "unknown"

    return {
        "status": status,
        "passed_count": passed,
        "failed_count": failed_total,
        "duration_sec": duration_sec,
    }


def _run_pytest(log_placeholder: st.delta_generator.DeltaGenerator) -> tuple[str, int]:
    _clear_allure_results()
    cmd = [
        sys.executable,
        "-m",
        "pytest",
        str(TESTS_WORKSPACE),
        f"--alluredir={ALLURE_RESULTS}",
        "-v",
    ]
    lines: list[str] = []
    try:
        process = subprocess.Popen(
            cmd,
            cwd=UCP_ROOT,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
    except OSError as exc:
        message = f"Не удалось запустить pytest: {exc}"
        log_placeholder.code(message, language="text")
        return message, -1

    assert process.stdout is not None
    for line in process.stdout:
        lines.append(line)
        log_placeholder.code("".join(lines), language="text")

    return_code = process.wait()
    return "".join(lines), return_code


def render() -> None:
    st.subheader("Автотесты")
    _ensure_workspace()

    py_files = _list_py_files()
    if not py_files:
        st.warning("В tests_workspace/ нет файлов .py.")
        return

    labels = [p.name for p in py_files]
    if "test_runner_file" not in st.session_state:
        st.session_state.test_runner_file = (
            DEFAULT_SAMPLE.name if DEFAULT_SAMPLE.exists() else labels[0]
        )
    if st.session_state.test_runner_file not in labels:
        st.session_state.test_runner_file = labels[0]

    col_select, col_new = st.columns([2, 1])
    with col_select:
        selected_name = st.selectbox(
            "Файл теста",
            options=labels,
            index=labels.index(st.session_state.test_runner_file),
            key="test_file_select",
        )
        st.session_state.test_runner_file = selected_name

    with col_new:
        new_file_name = st.text_input("Новый файл", placeholder="test_my_api.py")
        if st.button("Создать файл", use_container_width=True):
            name = new_file_name.strip()
            if not name:
                st.error("Укажите имя файла.")
            elif not name.endswith(".py"):
                st.error("Имя должно заканчиваться на .py")
            else:
                target = TESTS_WORKSPACE / name
                if target.exists():
                    st.error("Файл уже существует.")
                else:
                    try:
                        body = DEFAULT_SAMPLE_SOURCE if name == "test_sample_api.py" else ""
                        _write_file(target, body)
                        st.session_state.test_runner_file = name
                        st.success(f"Файл {name} создан.")
                        st.rerun()
                    except OSError as exc:
                        st.error(f"Не удалось создать файл: {exc}")

    current_path = TESTS_WORKSPACE / st.session_state.test_runner_file
    try:
        file_content = _read_file(current_path)
    except OSError as exc:
        st.error(f"Не удалось прочитать файл: {exc}")
        return

    editor_key = f"ace_{st.session_state.test_runner_file}"
    edited_code = st_ace(
        value=file_content,
        language="python",
        theme="monokai",
        font_size=14,
        height=360,
        key=editor_key,
        auto_update=True,
    )

    btn_save, btn_run = st.columns(2)
    with btn_save:
        if st.button("Сохранить тест", use_container_width=True):
            if edited_code is None:
                st.warning("Редактор пуст.")
            else:
                try:
                    _write_file(current_path, edited_code)
                    st.success("Тест сохранён.")
                except OSError as exc:
                    st.error(f"Не удалось сохранить: {exc}")

    with btn_run:
        run_clicked = st.button("▶ Запустить прогон", use_container_width=True)

    st.markdown("**Лог pytest**")
    log_area = st.empty()
    if not run_clicked:
        log_area.info("Нажмите «▶ Запустить прогон», чтобы запустить pytest.")
    else:
        with st.spinner("Выполняется прогон..."):
            console_output, exit_code = _run_pytest(log_area)
        summary = _parse_pytest_summary(console_output)
        run_date = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        try:
            append_test_run(
                run_date=run_date,
                status=str(summary["status"]),
                passed_count=int(summary["passed_count"]),
                failed_count=int(summary["failed_count"]),
                duration_sec=float(summary["duration_sec"]),
            )
        except (OSError, json.JSONDecodeError) as exc:
            st.error(f"Не удалось записать историю прогона: {exc}")

        if exit_code == 0:
            st.success(
                f"Прогон завершён: passed={summary['passed_count']}, "
                f"failed={summary['failed_count']}, {summary['duration_sec']} с"
            )
        else:
            st.warning(
                f"Прогон завершён с кодом {exit_code}: passed={summary['passed_count']}, "
                f"failed={summary['failed_count']}, {summary['duration_sec']} с"
            )

    st.markdown("---")
    st.markdown("**История запусков (последние 10)**")
    try:
        runs = load_test_runs()[:10]
    except (OSError, json.JSONDecodeError) as exc:
        st.error(f"Не удалось загрузить историю: {exc}")
        runs = []

    if not runs:
        st.info("История прогонов пока пуста.")
    else:
        st.dataframe(
            runs,
            use_container_width=True,
            hide_index=True,
            column_config={
                "run_date": st.column_config.TextColumn("Дата"),
                "status": st.column_config.TextColumn("Статус"),
                "passed_count": st.column_config.NumberColumn("Passed"),
                "failed_count": st.column_config.NumberColumn("Failed"),
                "duration_sec": st.column_config.NumberColumn("Длительность, с"),
            },
        )