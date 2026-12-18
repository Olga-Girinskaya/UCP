"""Генерация и просмотр Allure-отчётов в Streamlit."""

from __future__ import annotations

import socket
import subprocess
import sys
import time
from pathlib import Path

import streamlit as st
import streamlit.components.v1 as components

UCP_ROOT = Path(__file__).resolve().parent.parent
ALLURE_RESULTS = UCP_ROOT / "allure-results"
ALLURE_REPORT = UCP_ROOT / "allure-report"

ALLURE_INSTALL_HINT = """
**Allure CLI не найден в PATH.**

1. Установите **Java 8+** (нужна для Allure Commandline).
2. Установите Allure:
   - **Scoop:** `scoop install allure`
   - или скачайте архив с [GitHub Releases](https://github.com/allure-framework/allure2/releases), распакуйте и добавьте `bin` в PATH.
3. Проверьте в терминале: `allure --version`
"""


def _has_allure_results() -> bool:
    if not ALLURE_RESULTS.is_dir():
        return False
    for entry in ALLURE_RESULTS.iterdir():
        if entry.is_file() and entry.name != ".gitkeep":
            return True
        if entry.is_dir():
            return True
    return False


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _stop_report_server() -> None:
    proc = st.session_state.get("allure_server_proc")
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=3)
        except (OSError, subprocess.TimeoutExpired):
            try:
                proc.kill()
            except OSError:
                pass
    st.session_state.allure_server_proc = None
    st.session_state.allure_report_url = None


def _start_report_server(report_dir: Path) -> str | None:
    port = _pick_free_port()
    url = f"http://127.0.0.1:{port}/index.html"

    try:
        proc = subprocess.Popen(
            [
                "allure",
                "open",
                str(report_dir),
                "-p",
                str(port),
                "--host",
                "127.0.0.1",
            ],
            cwd=UCP_ROOT,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except FileNotFoundError:
        proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "http.server",
                str(port),
                "--bind",
                "127.0.0.1",
                "--directory",
                str(report_dir),
            ],
            cwd=UCP_ROOT,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    for _ in range(15):
        if proc.poll() is not None:
            return None
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.3):
                st.session_state.allure_server_proc = proc
                st.session_state.allure_report_url = url
                return url
        except OSError:
            time.sleep(0.2)

    if proc.poll() is None:
        proc.terminate()
    return None


def _run_allure_generate() -> tuple[bool, str]:
    ALLURE_REPORT.mkdir(parents=True, exist_ok=True)
    cmd = [
        "allure",
        "generate",
        str(ALLURE_RESULTS),
        "--clean",
        "-o",
        str(ALLURE_REPORT),
    ]
    try:
        completed = subprocess.run(
            cmd,
            cwd=UCP_ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except FileNotFoundError:
        return False, ALLURE_INSTALL_HINT.strip()

    if completed.returncode != 0:
        details = (completed.stderr or completed.stdout or "Неизвестная ошибка").strip()
        return False, f"Ошибка генерации Allure (код {completed.returncode}):\n\n{details}"

    index = ALLURE_REPORT / "index.html"
    if not index.is_file():
        return False, "Отчёт не найден: после генерации нет allure-report/index.html"

    return True, ""


def render() -> None:
    st.subheader("Allure Отчеты")

    if not _has_allure_results():
        st.warning(
            "В папке `allure-results/` нет результатов. "
            "Сначала запустите автотесты во вкладке **«3. Автотесты»** (кнопка «▶ Запустить прогон»)."
        )
        return

    result_count = sum(1 for p in ALLURE_RESULTS.iterdir() if p.name != ".gitkeep")
    st.caption(f"Файлов в allure-results/: {result_count}")

    if st.button("📊 Сгенерировать и открыть Allure Report", use_container_width=True):
        _stop_report_server()
        with st.spinner("Генерация отчёта..."):
            ok, message = _run_allure_generate()
        if not ok:
            if "Allure CLI" in message or "PATH" in message:
                st.error(message)
                st.markdown(ALLURE_INSTALL_HINT)
            else:
                st.error(message)
            return

        st.success("Отчёт сгенерирован в allure-report/.")
        with st.spinner("Запуск локального сервера отчёта..."):
            url = _start_report_server(ALLURE_REPORT)
        if url is None:
            st.error("Не удалось поднять сервер для просмотра отчёта.")
            return
        st.session_state.allure_report_ready = True
        st.rerun()

    url = st.session_state.get("allure_report_url")
    index_exists = (ALLURE_REPORT / "index.html").is_file()

    if url and index_exists:
        st.link_button("Открыть отчёт в новой вкладке", url, use_container_width=True)
        st.markdown("**Просмотр отчёта**")
        components.iframe(url, height=800, scrolling=True)
    elif index_exists:
        st.info(
            "Отчёт уже сгенерирован. Нажмите «📊 Сгенерировать и открыть Allure Report», "
            "чтобы обновить и открыть просмотр."
        )
    else:
        st.info("Нажмите кнопку выше, чтобы сгенерировать отчёт из текущих allure-results/.")