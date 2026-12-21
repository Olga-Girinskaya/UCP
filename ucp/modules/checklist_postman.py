"""Чек-листы, коллекции Postman и оформление задач/багов."""

from __future__ import annotations

import copy
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd
import streamlit as st

from storage import (
    load_checklists,
    load_collections,
    load_issues,
    new_check_id,
    new_checklist_id,
    new_collection_id,
    new_issue_id,
    save_checklists,
    save_collections,
    save_issues,
)

HTTP_METHODS = ("GET", "POST", "PUT", "DELETE", "PATCH")
POSTMAN_SCHEMA = "https://schema.getpostman.com/json/collection/v2.1.0/collection.json"
PROJECTS = ("UCP", "HERMES")
CHECKLIST_COLUMNS = (
    "ID",
    "Название",
    "Приоритет",
    "Предусловия",
    "Шаги воспроизведения",
    "Ожидаемый результат",
)
PROJECT_ROOT = Path(__file__).resolve().parents[2]
CURSOR_AGENT_TIMEOUT_SEC = 600

TABS = ("Чек-листы", "Коллекция Postman", "Задачи и баги")

CHECKLIST_CURSOR_TEMPLATE = """В проекте UCP составь чек-лист / тест-кейсы по задаче.

Перед работой прочитай и выполни:
- правило `.cursor/rules/ucp-development.mdc`
- skill `qa-test-cases`

Контекст:
- Файл данных: `ucp/data/checklists.json`
- Чек-лист: «{title}» (id: `{checklist_id}`, проект: {project})
- Исходное описание задачи лежит в поле `task_input` этой записи.

Задачи:
1. Прочитай `task_input` и покрой позитивные, негативные сценарии и граничные значения (BVA / классы эквивалентности).
2. Оформи результат в виде Markdown-таблицы (`ID`, `Название`, `Приоритет`, `Предусловия`, `Шаги воспроизведения`, `Ожидаемый результат`).
3. Запиши готовый чек-лист в поле `content` этой записи в `ucp/data/checklists.json` и сохрани файл.
4. В финальном ответе выведи ту же Markdown-таблицу целиком. Первая строка таблицы начинается с `| ID |`."""

POSTMAN_CURSOR_TEMPLATE = """В проекте UCP обнови коллекцию Postman по правилам проекта. Правки и дополнения разрешены: меняй существующие запросы и добавляй новые. Коллекцию с нуля не пересобирай, если она уже есть.

Перед любыми правками прочитай и выполни:
- правило `.cursor/rules/ucp-development.mdc`
- правило `.cursor/rules/ucp-bootstrap.mdc`
- skill `postman-collection-tests`
- skill `qa-postman`
Если указания расходятся, используй правило `qa-postman`.

Контекст:
- Файл коллекций: `ucp/data/collections.json`
- Коллекция: «{collection_name}» (id: `{collection_id}`)
- Источник чек-листа: {checklist_source}
- Импортированная коллекция — поле `postman` (папки, переменные, скрипты). Массив `checks` должен остаться с ней согласованным.
- Если поля `postman` нет — создай Postman Collection v2.1 и запиши его в `postman` и в `checks`.

Как править:
1. Прочитай коллекцию из `ucp/data/collections.json`. Не затирай запросы, папки и переменные, которых нет в задании.
2. Внеси изменения по чек-листу и блоку «Правки и дополнения».
3. Новый запрос добавляй и в `checks`, и в `postman` (в нужную папку, если она указана).
4. У изменённого запроса обнови и проверку в `checks`, и объект запроса в `postman`, включая вкладку Tests (`event` → `listen: test`).
5. URL и секреты — через переменные окружения (`{{{{baseUrl}}}}`, `{{{{token}}}}`). Названия запросов и тестов — на английском.
6. Сохрани `ucp/data/collections.json`.
7. Сохрани готовый к импорту JSON без служебных полей UCP: `ucp/data/exports/{safe_export_name}_postman.json` (каталог `exports` создай, если его нет).

Правки и дополнения:
{edits_block}"""

ISSUE_CURSOR_TEMPLATE = """В проекте UCP оформи {kind_accusative} для разработчиков строго по правилам.

Перед работой прочитай и выполни:
- skill `{skill_name}` (`.cursor/skills/{skill_name}/SKILL.md`)

Контекст:
- Файл данных: `ucp/data/issues.json`
- Запись: «{title}» (id: `{issue_id}`, тип: {kind}, область: {scope}, проект: {project})
- Сырое описание от QA лежит в поле `raw_input` этой записи.

Требования:
1. Заголовок и имя файла начинаются строго с `{scope}` без слов «Баг» или «Задача».
2. Соблюдай строгий порядок секций из skill `{skill_name}`. Не добавляй секции «Подсказки для реализации» и «Тест-идеи». Не добавляй от себя ссылки, в том числе на репозиторий Cursor и служебные ссылки; ссылки, которые пользователь указал в описании, сохраняй без изменений.
{extra_rule}3. Сформируй короткий понятный заголовок (без префикса `{scope}`) и запиши его в поле `title`, а готовый Markdown — в поле `formatted_text` этой записи в `ucp/data/issues.json`.
4. В финальном ответе выведи готовый Markdown целиком (начиная с `# {scope} ...`)."""


def _now_label() -> str:
    return datetime.now().strftime("%d.%m.%Y %H:%M")


def _cursor_agent_bin() -> str | None:
    for name in ("agent", "cursor-agent"):
        found = shutil.which(name)
        if found:
            return found
    fallback = Path.home() / "AppData" / "Local" / "cursor-agent" / "agent.cmd"
    if fallback.exists():
        return str(fallback)
    return None


def _cursor_node_argv() -> list[str] | None:
    versions = Path.home() / "AppData" / "Local" / "cursor-agent" / "versions"
    if not versions.is_dir():
        return None
    found = [
        path
        for path in versions.iterdir()
        if path.is_dir() and (path / "node.exe").is_file() and (path / "index.js").is_file()
    ]
    if not found:
        return None
    latest = max(found, key=lambda path: path.name)
    return [str(latest / "node.exe"), str(latest / "index.js")]


def _agent_argv(agent_bin: str, args: list[str]) -> list[str]:
    node_argv = _cursor_node_argv()
    if node_argv:
        return [*node_argv, *args]
    if sys.platform == "win32" and agent_bin.lower().endswith((".cmd", ".bat")):
        return ["cmd.exe", "/d", "/c", agent_bin, *args]
    return [agent_bin, *args]


def _agent_env() -> dict[str, str]:
    env = os.environ.copy()
    env.setdefault("CURSOR_INVOKED_AS", "agent")
    env.setdefault(
        "NODE_COMPILE_CACHE",
        str(Path.home() / "AppData" / "Local" / "cursor-compile-cache"),
    )
    return env


def _run_hidden(argv: list[str], *, timeout: int) -> subprocess.CompletedProcess[str]:
    kwargs: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": timeout,
        "cwd": str(PROJECT_ROOT),
        "env": _agent_env(),
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    return subprocess.run(argv, **kwargs)


def _cursor_agent_login_error(agent_bin: str) -> str | None:
    try:
        result = _run_hidden(_agent_argv(agent_bin, ["status"]), timeout=30)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"Не удалось проверить вход в Cursor Agent: {exc}"
    output = f"{result.stdout or ''}\n{result.stderr or ''}".strip()
    if result.returncode != 0 or "not logged in" in output.lower():
        return (
            "Cursor Agent CLI не авторизован. В терминале выполните `agent login`, "
            "войдите в аккаунт Cursor и повторите создание чек-листа."
        )
    return None


def _checklist_run_prompt(title: str, checklist_id: str, project: str, task_text: str) -> str:
    base = CHECKLIST_CURSOR_TEMPLATE.format(
        title=title,
        checklist_id=checklist_id,
        project=project,
    )
    return (
        f"{base}\n\n"
        "Текст задачи:\n"
        f"{task_text.strip()}\n\n"
        "Правила оформления из skill qa-test-cases:\n"
        "- Покрой позитивные, негативные сценарии и граничные значения.\n"
        "- Таблица Markdown: ID, Название, Приоритет, Предусловия, Шаги воспроизведения, Ожидаемый результат.\n"
        "- Один шаг — одно действие.\n"
        "- Skill лежит в профиле пользователя: `~/.cursor/skills/qa-test-cases/SKILL.md`.\n"
    )


_CHECKLIST_HEADER_HINTS = ("название", "приоритет", "предусловия", "шаги", "ожидаемый")


def _normalize_header_cell(cell: str) -> str:
    return re.sub(r"[*_`#\s]+", " ", cell).strip().casefold()


def _is_checklist_header(cells: list[str]) -> bool:
    normalized = [_normalize_header_cell(cell) for cell in cells]
    if any(cell == "id" or cell.startswith("id ") for cell in normalized):
        return True
    hits = sum(1 for hint in _CHECKLIST_HEADER_HINTS if any(hint in cell for cell in normalized))
    return hits >= 2 or (hits >= 1 and len(cells) >= 4)


def _extract_checklist_markdown(output: str) -> str:
    """Находит в выводе агента самую большую таблицу с шапкой чек-листа.

    Агент может обернуть таблицу в код-блок, добавить текст до и после и выделить шапку жирным,
    поэтому ищем любой блок строк с `|`, а не только строку, начинающуюся с `| ID |`.
    """
    text = (output or "").replace("\r\n", "\n").strip()
    if not text:
        return ""
    text = re.sub(r"^[ \t]*```[A-Za-z]*[ \t]*$", "", text, flags=re.MULTILINE)

    blocks: list[list[str]] = []
    current: list[str] = []
    for raw in text.splitlines():
        line = raw.strip().strip("`").strip()
        if line.startswith("|") and line.count("|") >= 2:
            current.append(line)
            continue
        if current:
            blocks.append(current)
            current = []
    if current:
        blocks.append(current)

    best: list[str] = []
    for block in blocks:
        if len(block) < 3:
            continue
        if not _is_checklist_header(_split_markdown_row(block[0])):
            continue
        if len(block) > len(best):
            best = block
    return "\n".join(best) if len(best) >= 3 else ""


def _write_checklist_content(checklist_id: str, content: str) -> None:
    items = load_checklists()
    item = _find_by_id(items, checklist_id)
    if item is None:
        raise ValueError("Чек-лист не найден.")
    item["content"] = content
    item["updated_at"] = _now_label()
    save_checklists(items)


def _run_cursor_checklist_agent(prompt: str) -> tuple[bool, str]:
    agent_bin = _cursor_agent_bin()
    if not agent_bin and not _cursor_node_argv():
        return False, (
            "Cursor Agent CLI не найден. Установите Cursor CLI и убедитесь, "
            "что команда `agent` доступна в PATH."
        )

    if agent_bin:
        login_error = _cursor_agent_login_error(agent_bin)
        if login_error:
            return False, login_error

    prompt_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            suffix=".txt",
            prefix="ucp-checklist-",
            delete=False,
        ) as prompt_file:
            prompt_file.write(prompt)
            prompt_path = Path(prompt_file.name)
        launch_prompt = (
            "Прочитай файл инструкции и выполни его полностью. "
            f"Путь: {prompt_path}. "
            "Обязательно сохрани Markdown-таблицу в поле content указанной записи "
            "файла ucp/data/checklists.json. "
            "В финальном ответе выведи ту же таблицу: первая строка начинается с | ID |."
        )
        argv = _agent_argv(
            agent_bin or "",
            [
                "--print",
                "--trust",
                "--force",
                "--sandbox",
                "disabled",
                "--workspace",
                str(PROJECT_ROOT),
                launch_prompt,
            ],
        )
        try:
            result = _run_hidden(argv, timeout=CURSOR_AGENT_TIMEOUT_SEC)
        except subprocess.TimeoutExpired:
            return False, f"Агент не завершил работу за {CURSOR_AGENT_TIMEOUT_SEC} с."
        except OSError as exc:
            return False, f"Не удалось запустить Cursor Agent: {exc}"
    finally:
        if prompt_path is not None:
            try:
                prompt_path.unlink(missing_ok=True)
            except OSError:
                pass

    output = "\n".join(
        part.strip() for part in (result.stdout or "", result.stderr or "") if part and part.strip()
    )
    if result.returncode != 0:
        return False, output or f"Агент завершился с кодом {result.returncode}."
    return True, output


def _postman_run_prompt(
    collection_name: str,
    collection_id: str,
    checklist_source: str,
    checklist_text: str,
    edits_block: str,
    *,
    include_checklist_text: bool = True,
) -> str:
    base = POSTMAN_CURSOR_TEMPLATE.format(
        collection_name=collection_name,
        collection_id=collection_id,
        checklist_source=checklist_source,
        safe_export_name=_safe_filename(collection_name, "collection"),
        edits_block=edits_block,
    )
    if not include_checklist_text:
        return base
    return (
        f"{base}\n\n"
        "Текст чек-листа:\n"
        f"{checklist_text.strip()}\n"
    )


def _run_cursor_postman_agent(prompt: str, collection_id: str) -> tuple[bool, str]:
    agent_bin = _cursor_agent_bin()
    if not agent_bin and not _cursor_node_argv():
        return False, (
            "Cursor Agent CLI не найден. Установите Cursor CLI и убедитесь, "
            "что команда `agent` доступна в PATH."
        )

    if agent_bin:
        login_error = _cursor_agent_login_error(agent_bin)
        if login_error:
            return False, login_error.replace(
                "повторите создание чек-листа.",
                "повторите создание коллекции.",
            )

    prompt_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            suffix=".txt",
            prefix="ucp-postman-",
            delete=False,
        ) as prompt_file:
            prompt_file.write(prompt)
            prompt_path = Path(prompt_file.name)
        launch_prompt = (
            "Прочитай файл инструкции и выполни его полностью. "
            f"Путь: {prompt_path}. "
            f"Обязательно сохрани коллекцию id `{collection_id}` в файле ucp/data/collections.json: "
            "запиши Postman Collection v2.1 в поле postman и согласованный массив checks. "
            "Не изменяй другие коллекции и другие файлы данных."
        )
        argv = _agent_argv(
            agent_bin or "",
            [
                "--print",
                "--trust",
                "--force",
                "--sandbox",
                "disabled",
                "--workspace",
                str(PROJECT_ROOT),
                launch_prompt,
            ],
        )
        try:
            result = _run_hidden(argv, timeout=CURSOR_AGENT_TIMEOUT_SEC)
        except subprocess.TimeoutExpired:
            return False, f"Агент не завершил работу за {CURSOR_AGENT_TIMEOUT_SEC} с."
        except OSError as exc:
            return False, f"Не удалось запустить Cursor Agent: {exc}"
    finally:
        if prompt_path is not None:
            try:
                prompt_path.unlink(missing_ok=True)
            except OSError:
                pass

    output = "\n".join(
        part.strip() for part in (result.stdout or "", result.stderr or "") if part and part.strip()
    )
    if result.returncode != 0:
        return False, output or f"Агент завершился с кодом {result.returncode}."
    return True, output


def _apply_checklist_fields(
    current: dict[str, Any],
    *,
    title: str,
    project: str,
    mode: str,
    task_input: str,
    content: str,
    content_field: str = "content",
    approved: bool | None = None,
) -> None:
    current["title"] = title.strip() or "Без названия"
    current["project"] = project
    current["mode"] = mode
    current["task_input"] = task_input
    current[content_field] = content
    if approved is not None:
        current["approved"] = bool(approved)
    current["updated_at"] = _now_label()


def _split_markdown_row(line: str) -> list[str]:
    text = line.strip()
    if text.startswith("|"):
        text = text[1:]
    if text.endswith("|"):
        text = text[:-1]
    return [cell.strip() for cell in text.split("|")]


def _is_markdown_separator(cells: list[str]) -> bool:
    if not cells:
        return False
    return all(re.fullmatch(r":?-{3,}:?", cell.replace(" ", "")) for cell in cells)


def _cell_markdown(value: str) -> str:
    text = value.replace("<br />", "\n").replace("<br/>", "\n").replace("<br>", "\n")
    return text.strip()


def _checklist_table(content: str) -> tuple[str, pd.DataFrame | None]:
    """Отделяет вводный текст от таблицы чек-листа."""
    prose: list[str] = []
    rows: list[list[str]] = []
    seen_table = False
    for line in content.replace("\r\n", "\n").splitlines():
        if line.strip().startswith("|"):
            seen_table = True
            cells = _split_markdown_row(line)
            if not cells or _is_markdown_separator(cells):
                continue
            rows.append(cells)
            continue
        if not seen_table:
            prose.append(line)
    if not rows:
        return "\n".join(prose).strip(), None

    headers = list(CHECKLIST_COLUMNS)
    first = [cell.casefold() for cell in rows[0]]
    if first[:1] == ["id"] or first == [name.casefold() for name in headers]:
        headers = rows[0]
        body = rows[1:]
    else:
        body = rows
    width = len(headers)
    normalized: list[list[str]] = []
    for row in body:
        cells = [_cell_markdown(cell) for cell in row]
        if len(cells) < width:
            cells.extend([""] * (width - len(cells)))
        normalized.append(cells[:width])
    if not normalized:
        return "\n".join(prose).strip(), None
    return "\n".join(prose).strip(), pd.DataFrame(normalized, columns=headers)


def _render_checklist_preview(title: str, content: str) -> None:
    prose, table = _checklist_table(content)
    with st.container(border=True):
        st.markdown(
            """
            <style>
            div[data-testid="stVerticalBlockBorderWrapper"]:has(.ucp-checklist-preview) {
                font-size: 0.82rem;
                line-height: 1.4;
            }
            div[data-testid="stVerticalBlockBorderWrapper"]:has(.ucp-checklist-preview) [data-testid="stMarkdownContainer"] p,
            div[data-testid="stVerticalBlockBorderWrapper"]:has(.ucp-checklist-preview) [data-testid="stMarkdownContainer"] li {
                font-size: 0.82rem;
                line-height: 1.4;
            }
            div[data-testid="stVerticalBlockBorderWrapper"]:has(.ucp-checklist-preview) [data-testid="stMarkdownContainer"] code {
                font-size: 0.78rem;
            }
            div[data-testid="stVerticalBlockBorderWrapper"]:has(.ucp-checklist-preview) h1,
            div[data-testid="stVerticalBlockBorderWrapper"]:has(.ucp-checklist-preview) h2,
            div[data-testid="stVerticalBlockBorderWrapper"]:has(.ucp-checklist-preview) h3 {
                font-size: 1.05rem;
                line-height: 1.3;
            }
            div[data-testid="stVerticalBlockBorderWrapper"]:has(.ucp-checklist-preview) [data-testid="stTable"] table,
            div[data-testid="stVerticalBlockBorderWrapper"]:has(.ucp-checklist-preview) [data-testid="stTable"] th,
            div[data-testid="stVerticalBlockBorderWrapper"]:has(.ucp-checklist-preview) [data-testid="stTable"] td {
                font-size: 0.8rem;
                line-height: 1.35;
            }
            </style>
            <div class="ucp-checklist-preview"></div>
            """,
            unsafe_allow_html=True,
        )
        if prose:
            st.markdown(prose)
        else:
            st.subheader(title.strip() or "Чек-лист")
        if table is not None:
            st.table(table, hide_index=True, alt="Таблица проверок чек-листа")
        elif not prose:
            st.markdown(content)


def _checklist_markdown_export(title: str, content: str) -> str:
    """Готовит валидный Markdown-файл с заголовком и шапкой таблицы."""
    clean_title = title.strip() or "Чек-лист"
    prose, table = _checklist_table(content)
    parts: list[str] = []
    if prose:
        if not prose.lstrip().startswith("#"):
            parts.append(f"# {clean_title}")
        parts.append(prose)
    else:
        parts.append(f"# {clean_title}")

    if table is not None:
        headers = [str(col).replace("|", r"\|") for col in table.columns]
        lines = [
            "| " + " | ".join(headers) + " |",
            "| " + " | ".join("---" for _ in headers) + " |",
        ]
        for row in table.itertuples(index=False, name=None):
            cells = [
                str(cell).replace("|", r"\|").replace("\n", "<br>")
                for cell in row
            ]
            lines.append("| " + " | ".join(cells) + " |")
        parts.append("\n".join(lines))
    elif not prose and content.strip():
        parts.append(content.strip())

    return "\n\n".join(parts).strip() + "\n"


def _checklist_md_filename(title: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\r\n]+', "_", title.strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ._")[:60]
    return f"{cleaned or 'checklist'}.md"


def _checklist_html_filename(title: str) -> str:
    return _checklist_md_filename(title).removesuffix(".md") + ".html"


def _checklist_html_export(title: str, content: str, created_at: str = "") -> str:
    """Готовит автономный HTML-файл чек-листа с таблицей и оформлением."""
    clean_title = title.strip() or "Чек-лист"
    prose, table = _checklist_table(content)
    parts: list[str] = [f"<h1>{html.escape(clean_title)}</h1>"]
    if created_at.strip():
        parts.append(f'<p class="meta">Создан: {html.escape(created_at.strip())}</p>')
    if prose:
        for block in prose.splitlines():
            line = block.strip()
            if line and not line.startswith("#"):
                parts.append(f"<p>{_format_inline_html(line)}</p>")

    if table is not None:
        thead = "".join(f"<th>{html.escape(str(col))}</th>" for col in table.columns)
        rows_html: list[str] = []
        for row in table.itertuples(index=False, name=None):
            tds = []
            for cell in row:
                lines = [_format_inline_html(part) for part in str(cell).split("\n")]
                tds.append(f"<td>{'<br>'.join(lines)}</td>")
            rows_html.append(f"<tr>{''.join(tds)}</tr>")
        parts.append(
            f"<table><thead><tr>{thead}</tr></thead><tbody>{''.join(rows_html)}</tbody></table>"
        )
    elif not prose and content.strip():
        escaped_body = "<br>".join(html.escape(line) for line in content.strip().splitlines())
        parts.append(f"<p>{escaped_body}</p>")

    body = "\n    ".join(parts)
    return (
        "<!DOCTYPE html>\n"
        '<html lang="ru">\n'
        "<head>\n"
        '  <meta charset="utf-8">\n'
        f"  <title>{html.escape(clean_title)}</title>\n"
        "  <style>\n"
        "    body { font-family: Inter, -apple-system, Segoe UI, Roboto, sans-serif; color: #1f2328; max-width: 1120px; margin: 28px auto; padding: 0 20px; line-height: 1.5; }\n"
        "    h1 { font-size: 1.5rem; margin: 0 0 6px 0; }\n"
        "    .meta { color: #57606a; font-size: 0.9rem; margin: 0 0 18px 0; }\n"
        "    table { width: 100%; border-collapse: collapse; margin-top: 12px; font-size: 0.92rem; }\n"
        "    th, td { border: 1px solid #d0d7de; padding: 8px 10px; vertical-align: top; text-align: left; }\n"
        "    th { background: #f6f8fa; font-weight: 600; }\n"
        "    tr:nth-child(even) td { background: #fbfcfd; }\n"
        "    code { background: #f6f8fa; padding: 1px 4px; border-radius: 4px; font-size: 0.88em; }\n"
        "  </style>\n"
        "</head>\n"
        "<body>\n"
        f"    {body}\n"
        "</body>\n"
        "</html>\n"
    )


def _reload_checklist_content(checklist_id: str) -> str:
    refreshed = load_checklists()
    item = _find_by_id(refreshed, checklist_id)
    if not item:
        return ""
    return str(item.get("content") or "")


_AUTO_ISSUE_TITLE = re.compile(r"\s*\(\d{2}\.\d{2}\.\d{4}\s+\d{2}:\d{2}\)\s*$")
_AUTO_CHECKLIST_TITLE = re.compile(r"^Новый чек-лист \(\d{2}\.\d{2}\.\d{4} \d{2}:\d{2}\)$")

ISSUE_PREVIEW_CSS = """
<style>
.st-key-iss_preview_box h1 {
  font-size: 1.25rem;
  margin: 0.25rem 0 0.5rem 0;
}
.st-key-iss_preview_box [data-testid="stHeaderActionElements"],
.st-key-iss_preview_box h1 a,
.st-key-iss_preview_box h2 a,
.st-key-iss_preview_box h3 a {
  display: none !important;
}
.st-key-iss_preview_box h2 {
  font-size: 1.05rem;
  margin: 0.75rem 0 0.25rem 0;
}
.st-key-iss_preview_box h3 {
  font-size: 0.95rem;
  margin: 0.5rem 0 0.25rem 0;
}
.st-key-iss_preview_box p,
.st-key-iss_preview_box li {
  font-size: 0.9rem;
}
.st-key-iss_split_dl [data-testid="stHorizontalBlock"] {
  gap: 0 !important;
}
.st-key-iss_split_dl [data-testid="stColumn"] {
  padding: 0 !important;
}
.st-key-iss_split_dl [class*="st-key-iss_dl_md_"] button {
  border-top-right-radius: 0 !important;
  border-bottom-right-radius: 0 !important;
}
.st-key-iss_split_dl [class*="st-key-iss_dl_html_"] button {
  border-top-left-radius: 0 !important;
  border-bottom-left-radius: 0 !important;
  border-left: none !important;
}
[class*="st-key-iss_open_"] button {
  white-space: normal;
  height: auto;
  min-height: 2.75rem;
  border-radius: 1rem;
  justify-content: flex-start;
  text-align: left;
}
[class*="st-key-iss_open_"] button p {
  white-space: normal;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  text-align: left;
  line-height: 1.25;
}
[data-baseweb="tooltip"] > div,
[role="tooltip"],
[data-baseweb="tooltip"] [data-baseweb="block"] {
  background-color: #ffffff !important;
  color: #1f2328 !important;
  border: 1px solid #d0d7de !important;
  box-shadow: 0 4px 12px rgba(0, 0, 0, 0.12) !important;
}
[data-baseweb="tooltip"] p,
[role="tooltip"] p {
  color: #1f2328 !important;
}
</style>
"""

ACTION_BUTTONS_CSS = """
<style>
[class*="st-key-cl_save_"] button,
[class*="st-key-cl_dl_"] button,
[class*="st-key-pm_save_"] button,
[class*="st-key-pm_dl_"] button,
[class*="st-key-iss_save_"] button,
[class*="st-key-iss_dl_"] button {
  background-color: rgba(151, 186, 30, 0.12) !important;
  border: 1px solid #97BA1E !important;
  color: #7D9D14 !important;
}
[class*="st-key-cl_save_"] button:hover:not(:disabled),
[class*="st-key-cl_dl_"] button:hover:not(:disabled),
[class*="st-key-pm_save_"] button:hover:not(:disabled),
[class*="st-key-pm_dl_"] button:hover:not(:disabled),
[class*="st-key-iss_save_"] button:hover:not(:disabled),
[class*="st-key-iss_dl_"] button:hover:not(:disabled) {
  background-color: rgba(151, 186, 30, 0.22) !important;
  border-color: #7D9D14 !important;
  color: #5E780E !important;
}
[class*="st-key-cl_save_"] button:disabled,
[class*="st-key-cl_dl_"] button:disabled,
[class*="st-key-pm_save_"] button:disabled,
[class*="st-key-pm_dl_"] button:disabled,
[class*="st-key-iss_save_"] button:disabled,
[class*="st-key-iss_dl_"] button:disabled {
  opacity: 0.45 !important;
}
</style>
"""

CHECKLIST_LIST_CSS = """
<style>
.st-key-cl_split_dl [data-testid="stHorizontalBlock"] {
  gap: 0 !important;
}
.st-key-cl_split_dl [data-testid="stColumn"] {
  padding: 0 !important;
}
.st-key-cl_split_dl [class*="st-key-cl_dl_md_"] button {
  border-top-right-radius: 0 !important;
  border-bottom-right-radius: 0 !important;
}
.st-key-cl_split_dl [class*="st-key-cl_dl_html_"] button {
  border-top-left-radius: 0 !important;
  border-bottom-left-radius: 0 !important;
  border-left: none !important;
}
[class*="st-key-cl_open_"] button {
  white-space: normal;
  height: auto;
  min-height: 2.75rem;
  border-radius: 1rem;
  justify-content: flex-start;
  text-align: left;
}
[class*="st-key-cl_open_"] button p {
  white-space: normal;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  text-align: left;
  line-height: 1.25;
}
</style>
"""


def _safe_filename(name: str, fallback: str = "item") -> str:
    cleaned = re.sub(r'[<>:"/\\|?*]+', "_", (name or "").strip())
    return cleaned or fallback


def _find_by_id(items: list[dict[str, Any]], item_id: str | None) -> dict[str, Any] | None:
    if not item_id:
        return None
    for item in items:
        if item.get("id") == item_id:
            return item
    return None


def _parse_headers(headers_json: str) -> list[dict[str, str]]:
    if not headers_json.strip():
        return []
    parsed = json.loads(headers_json)
    if not isinstance(parsed, dict):
        raise ValueError('Headers должны быть JSON-объектом вида {"Key": "Value"}.')
    return [{"key": str(k), "value": str(v), "type": "text"} for k, v in parsed.items()]


def _escape_js_string(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def build_postman_collection(collection_name: str, checks: list[dict[str, Any]]) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    for check in checks:
        title = str(check.get("title") or "Request")
        method = str(check.get("method") or "GET").upper()
        url = str(check.get("url") or "")
        expected_status = int(check.get("expected_status") or 200)
        headers_json = str(check.get("headers_json") or "")
        body = str(check.get("body") or "")

        header = _parse_headers(headers_json) if headers_json.strip() else []
        request: dict[str, Any] = {
            "method": method,
            "header": header,
            "url": url,
        }
        if body.strip() and method in ("POST", "PUT", "PATCH"):
            request["body"] = {
                "mode": "raw",
                "raw": body,
                "options": {"raw": {"language": "json"}},
            }
            has_content_type = any(h.get("key", "").lower() == "content-type" for h in header)
            if not has_content_type:
                request["header"] = [
                    *header,
                    {"key": "Content-Type", "value": "application/json", "type": "text"},
                ]

        safe_title = _escape_js_string(title)
        test_script = [
            f'pm.test("{safe_title}", function () {{',
            f"    pm.response.to.have.status({expected_status});",
            "});",
        ]
        items.append(
            {
                "name": title,
                "request": request,
                "event": [
                    {
                        "listen": "test",
                        "script": {"type": "text/javascript", "exec": test_script},
                    }
                ],
            }
        )

    return {
        "info": {"name": collection_name, "schema": POSTMAN_SCHEMA},
        "item": items,
    }


def _url_to_string(url: Any) -> str:
    if isinstance(url, str):
        return url
    if isinstance(url, dict):
        raw = url.get("raw")
        if isinstance(raw, str) and raw.strip():
            return raw
        host = url.get("host") or []
        path = url.get("path") or []
        host_part = ".".join(str(p) for p in host) if isinstance(host, list) else str(host)
        path_part = "/".join(str(p) for p in path) if isinstance(path, list) else str(path)
        protocol = str(url.get("protocol") or "https")
        if host_part:
            return f"{protocol}://{host_part}/{path_part}".rstrip("/")
    return ""


def _headers_to_json(header: Any) -> str:
    if not isinstance(header, list):
        return "{}"
    payload: dict[str, str] = {}
    for item in header:
        if not isinstance(item, dict) or item.get("disabled"):
            continue
        key = item.get("key")
        if key:
            payload[str(key)] = "" if item.get("value") is None else str(item.get("value"))
    return json.dumps(payload, ensure_ascii=False)


def _body_to_text(request: dict[str, Any]) -> tuple[str, str]:
    body = request.get("body")
    if not isinstance(body, dict):
        return "", ""
    mode = str(body.get("mode") or "")
    if mode == "raw":
        return str(body.get("raw") or ""), mode
    if mode == "graphql":
        graphql = body.get("graphql") if isinstance(body.get("graphql"), dict) else {}
        return str(graphql.get("query") or ""), mode
    if mode in ("urlencoded", "formdata"):
        return json.dumps(body.get(mode) or [], ensure_ascii=False, indent=2), mode
    return "", mode


def _test_script_text(events: Any) -> str:
    if not isinstance(events, list):
        return ""
    chunks: list[str] = []
    for event in events:
        if not isinstance(event, dict) or event.get("listen") != "test":
            continue
        script = event.get("script") if isinstance(event.get("script"), dict) else {}
        exec_lines = script.get("exec")
        if isinstance(exec_lines, list):
            chunks.append("\n".join(str(line) for line in exec_lines))
        elif isinstance(exec_lines, str):
            chunks.append(exec_lines)
    return "\n".join(chunks).strip()


def _expected_status_from_script(script: str) -> int:
    for pattern in (
        r"\.have\.status\(\s*(\d{3})\s*\)",
        r"response\.code\)\.to\.(?:eql|equal)\(\s*(\d{3})\s*\)",
        r"pm\.response\.code\)\.to\.be\.oneOf\(\s*\[(\d{3})",
        r"status\(\s*(\d{3})\s*\)",
    ):
        match = re.search(pattern, script)
        if match:
            return int(match.group(1))
    return 200


def _iter_request_items(items: Any, folder: str = ""):
    if not isinstance(items, list):
        return
    for item in items:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "Request")
        nested = item.get("item")
        has_request = isinstance(item.get("request"), dict)
        if isinstance(nested, list) and not has_request:
            next_folder = f"{folder} / {name}".strip(" /") if folder else name
            yield from _iter_request_items(nested, next_folder)
            continue
        if has_request:
            yield folder, item
            if isinstance(nested, list):
                next_folder = f"{folder} / {name}".strip(" /") if folder else name
                yield from _iter_request_items(nested, next_folder)


def _check_from_postman_item(folder: str, item: dict[str, Any]) -> dict[str, Any]:
    request = item.get("request") if isinstance(item.get("request"), dict) else {}
    method = str(request.get("method") or "GET").upper()
    body, body_mode = _body_to_text(request)
    script = _test_script_text(item.get("event"))
    check_id = str(item.get("_ucp_id") or new_check_id())
    item["_ucp_id"] = check_id
    return {
        "id": check_id,
        "title": str(item.get("name") or "Request"),
        "folder": folder,
        "method": method,
        "url": _url_to_string(request.get("url")),
        "headers_json": _headers_to_json(request.get("header")),
        "body": body,
        "body_mode": body_mode,
        "expected_status": _expected_status_from_script(script),
        "test_script": script,
        "is_checked": False,
    }


def parse_postman_collection(payload: Any) -> tuple[str, list[dict[str, Any]], dict[str, Any]]:
    """Разбор Postman Collection v2.0/v2.1 в коллекцию UCP и исходный документ."""
    if isinstance(payload, dict) and isinstance(payload.get("collection"), dict):
        payload = payload["collection"]
    if not isinstance(payload, dict):
        raise ValueError("Файл должен содержать JSON-объект коллекции Postman.")
    info = payload.get("info")
    items = payload.get("item")
    if not isinstance(info, dict) or not isinstance(items, list):
        raise ValueError("В файле нет полей info и item — это не Postman Collection.")
    schema = str(info.get("schema") or "")
    if schema and "collection" not in schema:
        raise ValueError("Схема файла не похожа на Postman Collection.")
    document = copy.deepcopy(payload)
    checks = [
        _check_from_postman_item(folder, item)
        for folder, item in _iter_request_items(document.get("item"))
    ]
    if not checks:
        raise ValueError("В коллекции нет запросов.")
    name = str(info.get("name") or "Imported collection").strip() or "Imported collection"
    return name, checks, document


def _remove_postman_item(node: Any, check_id: str) -> bool:
    if not isinstance(node, dict):
        return False
    items = node.get("item")
    if not isinstance(items, list):
        return False
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        if item.get("_ucp_id") == check_id:
            items.pop(index)
            return True
        if _remove_postman_item(item, check_id):
            return True
    return False


def remove_check_from_postman(collection: dict[str, Any], check_id: str) -> None:
    postman = collection.get("postman")
    if isinstance(postman, dict):
        _remove_postman_item(postman, check_id)


def _strip_ucp_ids(node: Any) -> None:
    if isinstance(node, dict):
        node.pop("_ucp_id", None)
        for value in node.values():
            _strip_ucp_ids(value)
    elif isinstance(node, list):
        for value in node:
            _strip_ucp_ids(value)


def export_postman_payload(collection: dict[str, Any], checks: list[dict[str, Any]]) -> dict[str, Any]:
    postman = collection.get("postman")
    if isinstance(postman, dict) and isinstance(postman.get("item"), list):
        payload = copy.deepcopy(postman)
        info = payload.get("info") if isinstance(payload.get("info"), dict) else {}
        info["name"] = str(collection.get("name") or info.get("name") or "UCP Collection")
        info.setdefault("schema", POSTMAN_SCHEMA)
        payload["info"] = info
        _strip_ucp_ids(payload)
        return payload
    return build_postman_collection(str(collection.get("name") or "UCP Collection"), checks)


def _exports_dir() -> Path:
    return Path(__file__).resolve().parent.parent / "data" / "exports"


def _sync_collection_requests(collection: dict[str, Any]) -> None:
    """Согласует checks и postman после импорта или работы агента."""
    postman = collection.get("postman")
    if isinstance(postman, dict) and isinstance(postman.get("item"), list):
        try:
            _name, checks, document = parse_postman_collection(postman)
        except ValueError:
            checks = []
            document = postman
        else:
            old_checked = {
                str(item.get("id")): bool(item.get("is_checked"))
                for item in collection.get("checks") or []
                if isinstance(item, dict) and item.get("id")
            }
            for check in checks:
                check_id = str(check.get("id") or "")
                if check_id in old_checked:
                    check["is_checked"] = old_checked[check_id]
            collection["checks"] = checks
            collection["postman"] = document
            return
    checks = collection.get("checks") if isinstance(collection.get("checks"), list) else []
    if checks:
        collection["postman"] = build_postman_collection(
            str(collection.get("name") or "UCP Collection"),
            checks,
        )


def _collection_download_block_reason(collection: dict[str, Any], checks: list[dict[str, Any]]) -> str:
    if not checks:
        return "Коллекция ещё не собрана. Выберите чек-лист и нажмите «Создать Postman коллекцию»."
    for check in checks:
        if not isinstance(check, dict):
            return "В коллекции есть повреждённая запись запроса. Соберите коллекцию заново."
        if not str(check.get("method") or "").strip() or not str(check.get("url") or "").strip():
            return "В коллекции есть запрос без метода или URL. Соберите коллекцию заново."
    try:
        payload = export_postman_payload(collection, checks)
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        return f"Не удалось подготовить JSON коллекции: {exc}"
    items = payload.get("item")
    if not isinstance(items, list) or not any(True for _folder, _item in _iter_request_items(items)):
        return "В JSON коллекции нет запросов. Соберите коллекцию по чек-листу."
    return ""


def _write_collection_export(collection: dict[str, Any], checks: list[dict[str, Any]]) -> Path:
    export_dir = _exports_dir()
    export_dir.mkdir(parents=True, exist_ok=True)
    payload = export_postman_payload(collection, checks)
    path = export_dir / f"{_safe_filename(str(collection.get('name') or 'collection'), 'collection')}_postman.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _checklist_text_for_postman(
    source_mode: str,
    approved_checklists: list[dict[str, Any]],
    selected_cl_id: str | None,
    draft_text: str,
) -> tuple[str, str]:
    if source_mode == "Из сохранённых":
        chosen = _find_by_id(approved_checklists, selected_cl_id)
        if not chosen:
            return "", "поле `checklist_draft` этой коллекции в `ucp/data/collections.json`"
        text = str(
            chosen.get("content")
            or chosen.get("manual_content")
            or chosen.get("task_input")
            or ""
        ).strip()
        source = (
            f"чек-лист «{chosen.get('title', 'Без названия')}» "
            f"(id: `{chosen.get('id')}`) в `ucp/data/checklists.json`"
        )
        return text, source
    return draft_text.strip(), "поле `checklist_draft` этой коллекции в `ucp/data/collections.json`"


BUG_SECTIONS = (
    "Контекст",
    "Проблема",
    "Шаги воспроизведения",
    "Фактический результат",
    "Ожидаемый результат",
    "Окружение",
    "Критерии приёмки",
)
TASK_SECTIONS = (
    "Контекст",
    "Цель",
    "Ожидаемое поведение",
    "Критерии приёмки",
)
FORBIDDEN_ISSUE_SECTIONS = (
    "Подсказки для реализации",
    "Тест-идеи",
)

PLACEHOLDER_ISSUE_TITLES = {"", "новая запись", "без названия", "краткая суть"}


def _issue_skill_name(kind: str) -> str:
    return "qa-bugs" if kind == "Баг" else "qa-tasks"


def _clean_issue_title(title: str) -> str:
    cleaned = re.sub(r"^\s*\[(Back|Front)\]\s*", "", (title or "").strip(), flags=re.IGNORECASE)
    cleaned = re.sub(r"^(Баг|Задача)\s*[:\-–—]?\s*", "", cleaned, flags=re.IGNORECASE).strip()
    return cleaned


def _derive_issue_title(raw_input: str, current_title: str) -> str:
    clean_current = _clean_issue_title(current_title)
    if clean_current.casefold() not in PLACEHOLDER_ISSUE_TITLES:
        return clean_current
    for line in (raw_input or "").replace("\r\n", "\n").splitlines():
        candidate = line.strip(" -•*\t")
        if not candidate:
            continue
        candidate = _clean_issue_title(candidate)
        if candidate:
            return candidate[:100].strip()
    return clean_current


def _resolve_issue_title(user_title: str, formatted_text: str = "", fallback: str = "") -> str:
    """Заголовок, введённый пользователем, не меняем; пустой заполняем из готового текста."""
    own = _clean_issue_title(user_title)
    if own.casefold() not in PLACEHOLDER_ISSUE_TITLES:
        return own
    from_md = _extract_title_from_markdown(formatted_text)
    if from_md.casefold() not in PLACEHOLDER_ISSUE_TITLES:
        return from_md
    fallback_clean = _clean_issue_title(fallback)
    return "" if fallback_clean.casefold() in PLACEHOLDER_ISSUE_TITLES else fallback_clean


def _extract_title_from_markdown(formatted_text: str) -> str:
    for line in (formatted_text or "").replace("\r\n", "\n").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            return _clean_issue_title(stripped.lstrip("#").strip())
        break
    return ""


def _sync_title_in_markdown(scope: str, title: str, formatted_text: str) -> str:
    text = (formatted_text or "").replace("\r\n", "\n")
    if not text.strip():
        return text
    clean_title = _clean_issue_title(title) or "Краткая суть"
    header = f"# {scope} {clean_title}"
    lines = text.splitlines()
    for idx, line in enumerate(lines):
        if line.strip():
            if line.strip().startswith("#"):
                lines[idx] = header
                return "\n".join(lines) + ("\n" if text.endswith("\n") else "")
            return f"{header}\n\n{text.lstrip()}"
    return f"{header}\n"


def _issue_cursor_command(
    *,
    kind: str,
    scope: str,
    project: str,
    title: str,
    issue_id: str,
) -> str:
    skill_name = _issue_skill_name(kind)
    extra_rule = (
        "3. Для бага не предлагай причину ошибки и способ её исправления.\n"
        if kind == "Баг"
        else ""
    )
    return ISSUE_CURSOR_TEMPLATE.format(
        kind_accusative="баг-репорт" if kind == "Баг" else "задачу",
        skill_name=skill_name,
        title=_clean_issue_title(title) or "Новая запись",
        issue_id=issue_id,
        kind=kind,
        scope=scope,
        project=project,
        extra_rule=extra_rule,
    )


def _issue_run_prompt(
    *,
    kind: str,
    scope: str,
    project: str,
    title: str,
    issue_id: str,
    raw_input: str,
) -> str:
    skill_name = _issue_skill_name(kind)
    base = _issue_cursor_command(
        kind=kind,
        scope=scope,
        project=project,
        title=title,
        issue_id=issue_id,
    )
    sections = BUG_SECTIONS if kind == "Баг" else TASK_SECTIONS
    sections_list = "\n".join(f"- ## {name}" for name in sections)
    return (
        f"{base}\n\n"
        "Произвольное описание от QA:\n"
        f"{raw_input.strip()}\n\n"
        f"Обязательные секции из skill {skill_name} в строгом порядке:\n"
        f"{sections_list}\n"
        f"- Skill лежит в `.cursor/skills/{skill_name}/SKILL.md`.\n"
        "- Не записывай файлы проекта: выведи только готовый Markdown в финальном ответе.\n"
    )


def _extract_issue_markdown(output: str, scope: str) -> str:
    text = (output or "").replace("\r\n", "\n").strip()
    if not text:
        return ""
    fenced = re.search(r"```(?:markdown|md)?\s*\n(#\s*\[(?:Back|Front)\].*?)```", text, flags=re.IGNORECASE | re.DOTALL)
    if fenced:
        return fenced.group(1).strip() + "\n"
    match = re.search(r"^#\s*\[(?:Back|Front)\]\s+.+$", text, flags=re.IGNORECASE | re.MULTILINE)
    if match:
        return _trim_issue_markdown(text[match.start():])
    scope_match = re.search(rf"^#\s*{re.escape(scope)}\s+.+$", text, flags=re.IGNORECASE | re.MULTILINE)
    if scope_match:
        return _trim_issue_markdown(text[scope_match.start():])
    return ""


def _trim_issue_markdown(markdown_text: str) -> str:
    """Отрезает пояснения агента, которые идут после последнего раздела шаблона."""
    result: list[str] = []
    section = ""
    prev_blank = False
    for line in markdown_text.splitlines():
        stripped = line.strip()
        if stripped.startswith("## "):
            section = stripped[3:].strip().casefold()
        elif (
            prev_blank
            and stripped
            and section == "критерии приёмки"
            and not re.match(r"^([-*]|\d+\.)\s", stripped)
        ):
            break
        prev_blank = not stripped
        result.append(line)
    return "\n".join(result).rstrip() + "\n"


def _run_cursor_issue_agent(prompt: str, issue_id: str, scope: str) -> tuple[bool, str]:
    agent_bin = _cursor_agent_bin()
    if not agent_bin and not _cursor_node_argv():
        return False, (
            "Cursor Agent CLI не найден. Установите Cursor CLI и убедитесь, "
            "что команда `agent` доступна в PATH."
        )

    prompt_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            suffix=".txt",
            prefix="ucp-issue-",
            delete=False,
        ) as prompt_file:
            prompt_file.write(prompt)
            prompt_path = Path(prompt_file.name)
        launch_prompt = (
            "Прочитай файл инструкции и выполни его полностью. "
            f"Путь: {prompt_path}. "
            "Не изменяй файлы проекта, в том числе ucp/data/issues.json. "
            f"В финальном ответе выведи готовый Markdown целиком, начиная с `# {scope} `."
        )
        argv = _agent_argv(
            agent_bin or "",
            [
                "--print",
                "--trust",
                "--force",
                "--sandbox",
                "disabled",
                "--workspace",
                str(PROJECT_ROOT),
                launch_prompt,
            ],
        )
        try:
            result = _run_hidden(argv, timeout=CURSOR_AGENT_TIMEOUT_SEC)
        except subprocess.TimeoutExpired:
            return False, f"Агент не завершил работу за {CURSOR_AGENT_TIMEOUT_SEC} с."
        except OSError as exc:
            return False, f"Не удалось запустить Cursor Agent: {exc}"
    finally:
        if prompt_path is not None:
            try:
                prompt_path.unlink(missing_ok=True)
            except OSError:
                pass

    output = "\n".join(
        part.strip() for part in (result.stdout or "", result.stderr or "") if part and part.strip()
    )
    if result.returncode != 0:
        login_error = _cursor_agent_login_error(agent_bin) if agent_bin else None
        if login_error:
            return False, login_error
        return False, output or f"Агент завершился с кодом {result.returncode}."
    return True, output


def _validate_issue_by_rules(kind: str, scope: str, title: str, formatted_text: str) -> list[str]:
    errors: list[str] = []
    skill_name = _issue_skill_name(kind)
    clean_title = _clean_issue_title(title)

    if clean_title.casefold() in PLACEHOLDER_ISSUE_TITLES:
        errors.append("Заполните поле «Заголовок» (без слов «Баг» и «Задача»).")

    text = (formatted_text or "").replace("\r\n", "\n").strip()
    if not text:
        errors.append(f"Соберите готовый текст по правилам `{skill_name}`.")
        return errors

    lines = [line.strip() for line in text.splitlines() if line.strip()]
    first_line = lines[0] if lines else ""
    if not first_line.startswith(f"# {scope} "):
        errors.append(f"Первая строка готового текста должна начинаться с `# {scope} <Заголовок>`.")
    else:
        after_scope = first_line[len(f"# {scope} "):].strip()
        if not after_scope or after_scope.casefold() in PLACEHOLDER_ISSUE_TITLES:
            errors.append("В заголовке готового текста укажите суть после префикса.")
        elif re.match(r"^(Баг|Задача)\b", after_scope, flags=re.IGNORECASE):
            errors.append("Заголовок не должен начинаться со слов «Баг» или «Задача».")

    found_sections = [
        line[3:].strip()
        for line in lines
        if line.startswith("## ")
    ]
    found_lower = [s.casefold() for s in found_sections]

    for forbidden in FORBIDDEN_ISSUE_SECTIONS:
        if forbidden.casefold() in found_lower:
            errors.append(f"Уберите запрещённую секцию `## {forbidden}`.")

    if kind == "Задача" and "проблема" in found_lower:
        errors.append("Для задачи по `qa-tasks` секция `## Проблема` не используется (включите её в `## Контекст`).")

    expected = BUG_SECTIONS if kind == "Баг" else TASK_SECTIONS
    missing = [sec for sec in expected if sec.casefold() not in found_lower]
    if missing:
        errors.append(
            f"Не хватает секций по правилам `{skill_name}`: " + ", ".join(f"`## {s}`" for s in missing) + "."
        )
    else:
        positions = [found_lower.index(sec.casefold()) for sec in expected]
        if positions != sorted(positions):
            errors.append(
                f"Нарушен порядок секций по правилам `{skill_name}`: " + " → ".join(expected) + "."
            )

    return errors


def _format_inline_html(text: str) -> str:
    escaped = html.escape(text)
    escaped = re.sub(r"`([^`]+)`", r"<code>\1</code>", escaped)
    escaped = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", escaped)
    return escaped


def _issue_markdown_to_html_fragment(markdown_text: str) -> str:
    """Преобразует Markdown задачи/бага в HTML-фрагмент (для экспорта и копирования с форматированием)."""
    body_parts: list[str] = []
    list_tag: str | None = None

    def close_list() -> None:
        nonlocal list_tag
        if list_tag:
            body_parts.append(f"</{list_tag}>")
            list_tag = None

    for raw_line in (markdown_text or "").replace("\r\n", "\n").splitlines():
        line = raw_line.strip()
        if not line:
            close_list()
            continue
        if line.startswith("### "):
            close_list()
            body_parts.append(f"<h3>{_format_inline_html(line[4:].strip())}</h3>")
            continue
        if line.startswith("## "):
            close_list()
            body_parts.append(f"<h2>{_format_inline_html(line[3:].strip())}</h2>")
            continue
        if line.startswith("# "):
            close_list()
            body_parts.append(f"<h1>{_format_inline_html(line[2:].strip())}</h1>")
            continue
        ol_match = re.match(r"^\d+\.\s+(.+)$", line)
        if ol_match:
            if list_tag != "ol":
                close_list()
                list_tag = "ol"
                body_parts.append("<ol>")
            body_parts.append(f"<li>{_format_inline_html(ol_match.group(1))}</li>")
            continue
        ul_match = re.match(r"^[-*]\s+(.+)$", line)
        if ul_match:
            if list_tag != "ul":
                close_list()
                list_tag = "ul"
                body_parts.append("<ul>")
            body_parts.append(f"<li>{_format_inline_html(ul_match.group(1))}</li>")
            continue
        close_list()
        body_parts.append(f"<p>{_format_inline_html(line)}</p>")

    close_list()
    return "\n    ".join(body_parts)


def _issue_markdown_to_html(title: str, markdown_text: str) -> str:
    """Преобразует Markdown задачи/бага в автономный HTML-документ."""
    doc_title = html.escape(title or "Issue")
    content_html = _issue_markdown_to_html_fragment(markdown_text)
    return (
        "<!DOCTYPE html>\n"
        '<html lang="ru">\n'
        "<head>\n"
        '  <meta charset="utf-8">\n'
        f"  <title>{doc_title}</title>\n"
        "  <style>\n"
        "    body { font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; "
        "max-width: 860px; margin: 2rem auto; padding: 0 1.25rem; line-height: 1.55; color: #1f2328; }\n"
        "    h1 { font-size: 1.4rem; border-bottom: 1px solid #d0d7de; padding-bottom: 0.4rem; }\n"
        "    h2 { font-size: 1.1rem; margin-top: 1.25rem; color: #24292f; }\n"
        "    h3 { font-size: 1rem; margin-top: 1rem; }\n"
        "    code { background: #f6f8fa; padding: 0.15rem 0.35rem; border-radius: 4px; font-size: 0.9em; }\n"
        "    ul, ol { padding-left: 1.5rem; }\n"
        "    li { margin: 0.25rem 0; }\n"
        "  </style>\n"
        "</head>\n"
        "<body>\n"
        f"    {content_html}\n"
        "</body>\n"
        "</html>\n"
    )


def build_issue_template(kind: str, scope: str, title: str, raw_input: str) -> str:
    clean_title = _derive_issue_title(raw_input, title)
    header = f"# {scope} {clean_title or 'Краткая суть'}"
    context_text = raw_input.strip() or "<опишите контекст>"

    if kind == "Баг":
        return (
            f"{header}\n\n"
            f"## Контекст\n{context_text}\n\n"
            "## Проблема\n<опишите наблюдаемую ошибку без предположений о причине>\n\n"
            "## Шаги воспроизведения\n"
            "1. <действие 1>\n"
            "2. <действие 2>\n\n"
            "## Фактический результат\n<что происходит сейчас>\n\n"
            "## Ожидаемый результат\n<как должно работать>\n\n"
            "## Окружение\n<метод, путь, параметры, хост>\n\n"
            "## Критерии приёмки\n"
            "- <наблюдаемый результат 1>\n"
            "- <наблюдаемый результат 2>\n"
        )

    return (
        f"{header}\n\n"
        f"## Контекст\n{context_text}\n\n"
        "## Цель\n<чего нужно достичь>\n\n"
        "## Ожидаемое поведение\n"
        "1. <поведение 1>\n"
        "2. <поведение 2>\n\n"
        "## Критерии приёмки\n"
        "- <критерий 1>\n"
        "- <критерий 2>\n"
    )


_CHECKLIST_EDITOR_KEY_PREFIXES = (
    "cl_title_",
    "cl_proj_",
    "cl_mode_",
    "cl_task_",
    "cl_md_",
    "cl_manual_",
    "cl_approved_",
)


def _checklist_base_values(record: dict[str, Any]) -> dict[str, str]:
    mode = str(record.get("mode") or "")
    if mode not in ("Создать по задаче (Cursor)", "Вставить свой без формата"):
        mode = "Создать по задаче (Cursor)"
    return {
        "title": str(record.get("title") or ""),
        "project": str(record.get("project") or "UCP"),
        "mode": mode,
        "task_input": str(record.get("task_input") or ""),
        "content": str(record.get("content") or ""),
        "manual_content": str(record.get("manual_content") or ""),
        "approved": "1" if bool(record.get("approved")) else "0",
    }


def _checklist_editor_values(cid: str, base: dict[str, str]) -> dict[str, str]:
    approved_val = st.session_state.get(f"cl_approved_{cid}", base["approved"] == "1")
    return {
        "title": str(st.session_state.get(f"cl_title_{cid}", base["title"]) or ""),
        "project": str(st.session_state.get(f"cl_proj_{cid}", base["project"]) or "UCP"),
        "mode": str(st.session_state.get(f"cl_mode_{cid}", base["mode"]) or base["mode"]),
        "task_input": str(st.session_state.get(f"cl_task_{cid}", base["task_input"]) or ""),
        "content": str(st.session_state.get(f"cl_md_{cid}", base["content"]) or ""),
        "manual_content": str(st.session_state.get(f"cl_manual_{cid}", base["manual_content"]) or ""),
        "approved": "1" if bool(approved_val) else "0",
    }


_CHECKLIST_FIELD_LABELS = {
    "title": "название",
    "project": "проект",
    "mode": "способ создания",
    "task_input": "описание задачи",
    "content": "текст чек-листа",
    "manual_content": "текст чек-листа",
    "approved": "признак «Подтверждён»",
}


def _checklist_changed_labels(base: dict[str, str], values: dict[str, str]) -> list[str]:
    seen: list[str] = []
    for key, label in _CHECKLIST_FIELD_LABELS.items():
        if values[key].strip() != base[key].strip() and label not in seen:
            seen.append(label)
    return seen


def _checklist_has_unsaved(record: dict[str, Any]) -> bool:
    cid = str(record.get("id") or "")
    if not cid:
        return False
    draft = st.session_state.get("draft_checklist")
    if isinstance(draft, dict) and str(draft.get("id") or "") == cid:
        return True
    base = _checklist_base_values(record)
    values = _checklist_editor_values(cid, base)
    return any(values[field].strip() != base[field].strip() for field in base)


def _discard_checklist_editor_state(cid: str | None) -> None:
    if not cid:
        return
    for prefix in _CHECKLIST_EDITOR_KEY_PREFIXES:
        st.session_state.pop(f"{prefix}{cid}", None)
    st.session_state.pop(f"cl_md_{cid}_synced", None)
    st.session_state.pop(f"cl_manual_{cid}_synced", None)


def _create_blank_checklist_record() -> dict[str, Any]:
    now_label = _now_label()
    return {
        "id": new_checklist_id(),
        "title": "Новый чек-лист",
        "project": "UCP",
        "mode": "Создать по задаче (Cursor)",
        "task_input": "",
        "content": "",
        "approved": False,
        "created_at": now_label,
        "updated_at": now_label,
    }


def _save_active_checklist() -> bool:
    try:
        checklists = load_checklists()
        draft = st.session_state.get("draft_checklist")
        if isinstance(draft, dict):
            record, is_draft = draft, True
        else:
            cid = st.session_state.get("selected_checklist_id")
            record, is_draft = _find_by_id(checklists, cid), False
        if record is None:
            return False
        values = _checklist_editor_values(str(record["id"]), _checklist_base_values(record))
        record["title"] = values["title"].strip() or "Без названия"
        record["project"] = values["project"]
        record["mode"] = values["mode"]
        record["task_input"] = values["task_input"]
        record["content"] = values["content"]
        record["manual_content"] = values["manual_content"]
        record["approved"] = values["approved"] == "1"
        record["updated_at"] = _now_label()
        if is_draft and not any(item.get("id") == record.get("id") for item in checklists):
            checklists.insert(0, record)
        save_checklists(checklists)
        if is_draft:
            st.session_state.pop("draft_checklist", None)
            st.session_state.selected_checklist_id = record["id"]
        return True
    except (OSError, json.JSONDecodeError):
        return False


def _apply_checklist_target(target: tuple[str, Any]) -> None:
    kind, value = target
    if kind == "new":
        st.session_state["draft_checklist"] = _create_blank_checklist_record()
    elif kind == "checklist":
        st.session_state.pop("draft_checklist", None)
        st.session_state.selected_checklist_id = value
    elif kind == "tab":
        st.session_state.pop("draft_checklist", None)
        _set_active_tab(value)


@st.dialog("Несохранённые изменения")
def _checklist_unsaved_dialog() -> None:
    st.write("Вы выходите без сохранения. Хотите выйти или сохранить?")
    c_out, c_save, c_stay = st.columns(3)
    with c_out:
        if st.button("Выйти без сохранения", width="stretch", key="cl_leave_discard"):
            st.session_state["cl_leave_decision"] = "discard"
            st.rerun()
    with c_save:
        if st.button("Сохранить", type="primary", width="stretch", key="cl_leave_save"):
            st.session_state["cl_leave_decision"] = "save"
            st.rerun()
    with c_stay:
        if st.button("Остаться", width="stretch", key="cl_leave_stay"):
            st.session_state["cl_leave_decision"] = "stay"
            st.rerun()


def _cl_nav_or_confirm(target: tuple[str, Any], active_record: dict[str, Any] | None) -> bool:
    """True — можно перейти сразу; False — открыто окно подтверждения."""
    if active_record is None:
        return True
    if target == ("checklist", active_record.get("id")):
        return True
    if _checklist_has_unsaved(active_record):
        st.session_state["cl_nav_target"] = target
        _checklist_unsaved_dialog()
        return False
    return True


def _handle_checklist_unsaved_decision() -> None:
    """Обрабатывает выбор в окне «Несохранённые изменения» для чек-листов до отрисовки виджетов."""
    decision = st.session_state.pop("cl_leave_decision", None)
    target = st.session_state.pop("cl_nav_target", None)
    if not decision or not target:
        return
    if decision == "stay":
        if target[0] == "tab":
            _set_active_tab(TABS[0])
        return
    if decision == "save" and not _save_active_checklist():
        st.session_state["cl_agent_flash"] = ("error", "Не удалось сохранить чек-лист.")
        if target[0] == "tab":
            _set_active_tab(TABS[0])
        return
    draft = st.session_state.get("draft_checklist")
    old_cid = draft.get("id") if isinstance(draft, dict) else st.session_state.get("selected_checklist_id")
    _discard_checklist_editor_state(old_cid)
    st.session_state["cl_dirty"] = False
    _apply_checklist_target(target)


def _render_checklists_tab() -> None:
    try:
        checklists = load_checklists()
    except (OSError, json.JSONDecodeError) as exc:
        st.error(f"Не удалось загрузить чек-листы: {exc}")
        return

    renamed = False
    for item in checklists:
        if _AUTO_CHECKLIST_TITLE.match(str(item.get("title") or "")):
            item["title"] = "Новый чек-лист"
            st.session_state.pop(f"cl_title_{item.get('id')}", None)
            renamed = True
    if renamed:
        try:
            save_checklists(checklists)
        except OSError as exc:
            st.error(f"Не удалось обновить названия: {exc}")

    if "selected_checklist_id" not in st.session_state:
        st.session_state.selected_checklist_id = checklists[0]["id"] if checklists else None

    draft_checklist = st.session_state.get("draft_checklist")
    is_draft = isinstance(draft_checklist, dict)
    active_record = draft_checklist if is_draft else _find_by_id(checklists, st.session_state.selected_checklist_id)
    col_list, col_editor = st.columns([1, 2], gap="large")

    with col_list:
        st.markdown("**Сохранённые чек-листы**")
        if st.button("+ Новый чек-лист", width="stretch", type="primary"):
            if _cl_nav_or_confirm(("new", None), active_record):
                _apply_checklist_target(("new", None))
                st.rerun()

        if not checklists and not is_draft:
            st.info("Чек-листов пока нет. Нажмите «+ Новый чек-лист».")
        else:
            ids = [c["id"] for c in checklists if c.get("id")]
            if ids and st.session_state.selected_checklist_id not in ids:
                st.session_state.selected_checklist_id = ids[0]

            st.html(CHECKLIST_LIST_CSS)
            if is_draft:
                draft_id = str(draft_checklist.get("id") or "draft")
                draft_label = str(draft_checklist.get("title") or "Новый чек-лист").strip() or "Новый чек-лист"
                _, c_draft_open = st.columns([1, 6], vertical_alignment="center")
                with c_draft_open:
                    st.button(
                        draft_label,
                        key=f"cl_open_draft_{draft_id}",
                        type="primary",
                        width="stretch",
                    )

            selected_for_delete: list[str] = []
            for item in checklists:
                item_id = item.get("id")
                if not item_id:
                    continue
                is_active = (not is_draft) and (item_id == st.session_state.selected_checklist_id)
                label = str(item.get("title") or "Без названия").strip() or "Без названия"
                c_chk, c_open = st.columns([1, 6], vertical_alignment="center")
                with c_chk:
                    if st.checkbox(
                        f"Выбрать {label}",
                        key=f"cl_del_chk_{item_id}",
                        label_visibility="collapsed",
                    ):
                        selected_for_delete.append(item_id)
                with c_open:
                    if st.button(
                        label,
                        key=f"cl_open_{item_id}",
                        type="primary" if is_active else "secondary",
                        width="stretch",
                    ):
                        if _cl_nav_or_confirm(("checklist", item_id), active_record):
                            _apply_checklist_target(("checklist", item_id))
                            st.rerun()

            delete_label = (
                f"Удалить выбранные ({len(selected_for_delete)})"
                if selected_for_delete
                else "Удалить выбранные"
            )
            if st.button(
                delete_label,
                width="stretch",
                disabled=not selected_for_delete,
                key="cl_del_selected_btn",
            ):
                to_delete = set(selected_for_delete)
                checklists = [c for c in checklists if c.get("id") not in to_delete]
                for deleted_id in to_delete:
                    st.session_state.pop(f"cl_del_chk_{deleted_id}", None)
                try:
                    save_checklists(checklists)
                    if st.session_state.selected_checklist_id in to_delete:
                        st.session_state.selected_checklist_id = checklists[0]["id"] if checklists else None
                    st.rerun()
                except OSError as exc:
                    st.error(f"Не удалось удалить: {exc}")

    with col_editor:
        current = draft_checklist if is_draft else _find_by_id(checklists, st.session_state.selected_checklist_id)
        if not current:
            st.info("Выберите чек-лист слева или создайте новый.")
            return

        cid = current["id"]
        created_at = str(current.get("created_at") or current.get("updated_at") or "").strip()
        c_meta, c_appr = st.columns([3, 1], vertical_alignment="center")
        with c_meta:
            if created_at:
                st.caption(f"Создан: {created_at}")
        with c_appr:
            approved = st.checkbox(
                "Подтверждён",
                value=bool(current.get("approved")),
                key=f"cl_approved_{cid}",
            )

        mode = _sticky_segmented_control(
            "Способ создания",
            options=["Создать по задаче (Cursor)", "Вставить свой без формата"],
            default=current.get("mode") if current.get("mode") in ("Создать по задаче (Cursor)", "Вставить свой без формата") else "Создать по задаче (Cursor)",
            key=f"cl_mode_{cid}",
        )

        c_title, c_proj = st.columns([3, 1])
        with c_title:
            title = st.text_input(
                "Название / номер задачи",
                value=str(current.get("title") or ""),
                key=f"cl_title_{cid}",
                placeholder="Например: UCP-142 · Авторизация пользователя",
            )
        with c_proj:
            proj_idx = PROJECTS.index(current["project"]) if current.get("project") in PROJECTS else 0
            project = st.selectbox("Проект", PROJECTS, index=proj_idx, key=f"cl_proj_{cid}")

        flash = st.session_state.pop("cl_agent_flash", None)
        if isinstance(flash, tuple) and len(flash) == 2:
            kind, message = flash
            if kind == "success":
                st.success(message)
            elif kind == "warning":
                st.warning(message)
            else:
                st.error(message)
        task_input = str(current.get("task_input") or "")
        if mode == "Создать по задаче (Cursor)":
            task_input = st.text_area(
                "Описание задачи / требования",
                value=task_input,
                height=150,
                key=f"cl_task_{cid}",
                placeholder="Вставьте описание из Jira, эндпоинт, контракт или требования в свободной форме…",
            )
            st.caption("Введите текст задачи и нажмите «Создать чек-лист» — агент Cursor выполнит команду и запишет результат ниже.")
            if st.button(
                "Создать чек-лист",
                type="primary",
                width="stretch",
                key=f"cl_gen_{cid}",
                icon=":material/smart_toy:",
            ):
                if not str(task_input or "").strip():
                    st.error("Введите описание задачи / требования.")
                else:
                    _apply_checklist_fields(
                        current,
                        title=title,
                        project=project,
                        mode=mode,
                        task_input=task_input,
                        content=str(current.get("content") or ""),
                    )
                    if is_draft and not any(item.get("id") == cid for item in checklists):
                        checklists.insert(0, current)
                    try:
                        save_checklists(checklists)
                        if is_draft:
                            st.session_state.pop("draft_checklist", None)
                            st.session_state.selected_checklist_id = cid
                    except OSError as exc:
                        st.error(f"Не удалось сохранить описание задачи: {exc}")
                    else:
                        prompt = _checklist_run_prompt(
                            title.strip() or str(current.get("title") or "Без названия"),
                            cid,
                            project,
                            task_input,
                        )
                        with st.status("Агент Cursor составляет чек-лист…", expanded=True) as status_box:
                            ok, agent_output = _run_cursor_checklist_agent(prompt)
                            if ok:
                                status_box.update(label="Агент завершил работу", state="complete")
                            else:
                                status_box.update(label="Не удалось создать чек-лист", state="error")
                        if not ok:
                            st.error(agent_output or "Не удалось создать чек-лист.")
                        else:
                            try:
                                new_content = _reload_checklist_content(cid)
                                if not new_content.strip():
                                    extracted = _extract_checklist_markdown(agent_output)
                                    if extracted:
                                        _write_checklist_content(cid, extracted)
                                        new_content = extracted
                            except (OSError, json.JSONDecodeError, ValueError) as exc:
                                st.error(f"Агент завершил работу, но чек-лист не удалось сохранить: {exc}")
                            else:
                                st.session_state.pop(f"cl_md_{cid}", None)
                                st.session_state.pop(f"cl_md_{cid}_synced", None)
                                if new_content.strip():
                                    st.session_state.cl_agent_flash = (
                                        "success",
                                        "Чек-лист создан и записан в поле ниже.",
                                    )
                                else:
                                    st.session_state.cl_agent_flash = (
                                        "warning",
                                        "Агент завершил работу, но таблица чек-листа не найдена. Проверьте описание задачи и повторите запуск.",
                                    )
                                st.rerun()

        is_cursor_mode = mode == "Создать по задаче (Cursor)"
        content_field = "content" if is_cursor_mode else "manual_content"
        stored_content = str(current.get(content_field) or "")
        content_key = f"cl_md_{cid}" if is_cursor_mode else f"cl_manual_{cid}"
        synced_key = f"{content_key}_synced"
        if content_key not in st.session_state or st.session_state.get(synced_key) != stored_content:
            st.session_state[content_key] = stored_content
            st.session_state[synced_key] = stored_content

        if is_cursor_mode:
            if stored_content.strip():
                _, preview_table = _checklist_table(stored_content)
                preview_label = (
                    f"Готовый чек-лист ({len(preview_table)} проверок)"
                    if preview_table is not None
                    else "Готовый чек-лист"
                )
                with st.expander(preview_label, expanded=False):
                    _render_checklist_preview(title, stored_content)
            else:
                st.info("Готовый чек-лист появится здесь после нажатия «Создать чек-лист».")

            with st.expander("Редактировать чек-лист в формате Markdown", expanded=False):
                content = st.text_area(
                    "Редактировать чек-лист в формате Markdown",
                    height=260,
                    key=content_key,
                    label_visibility="collapsed",
                    placeholder="Markdown-таблица чек-листа — появится после генерации или можно отредактировать вручную…",
                )
        else:
            content = st.text_area(
                "Чек-лист (свободная форма)",
                height=260,
                key=content_key,
                placeholder="Вставьте или напишите чек-лист в свободной форме…",
            )

        is_dirty = _checklist_has_unsaved(current)
        st.session_state["cl_dirty"] = is_dirty
        save_note = st.session_state.pop("cl_save_note", None)
        if save_note:
            st.success(save_note)

        b_save, b_dl = st.columns(2)
        with b_save:
            if st.button("Сохранить чек-лист", width="stretch", key=f"cl_save_{cid}"):
                saved_values = {
                    "title": title.strip() or "Без названия",
                    "project": project,
                    "mode": mode,
                    "task_input": task_input,
                    "content": content if content_field == "content" else str(current.get("content") or ""),
                    "manual_content": content if content_field == "manual_content" else str(current.get("manual_content") or ""),
                    "approved": "1" if approved else "0",
                }
                changed_labels = _checklist_changed_labels(_checklist_base_values(current), saved_values)
                saved_label = _now_label()
                if changed_labels:
                    save_message = f"Сохранено {saved_label}: " + ", ".join(changed_labels) + "."
                else:
                    save_message = f"Изменений не было, запись уже сохранена ({saved_label})."
                _apply_checklist_fields(
                    current,
                    title=title,
                    project=project,
                    mode=mode,
                    task_input=task_input,
                    content=content,
                    content_field=content_field,
                    approved=approved,
                )
                if is_draft and not any(item.get("id") == cid for item in checklists):
                    checklists.insert(0, current)
                try:
                    save_checklists(checklists)
                    if is_draft:
                        st.session_state.pop("draft_checklist", None)
                        st.session_state.selected_checklist_id = cid
                    st.session_state[synced_key] = content
                    st.session_state["cl_save_note"] = save_message
                    st.rerun()
                except OSError as exc:
                    st.error(f"Не удалось сохранить: {exc}")

        with b_dl:
            has_content = bool(content.strip())
            md_bytes = (
                _checklist_markdown_export(title, content).encode("utf-8")
                if has_content
                else b""
            )
            html_bytes = (
                _checklist_html_export(title, content, created_at=created_at).encode("utf-8")
                if has_content
                else b""
            )
            with st.container(key="cl_split_dl"):
                c_dl_md, c_dl_html = st.columns(2, gap=None)
                with c_dl_md:
                    st.download_button(
                        "Скачать .md",
                        data=md_bytes,
                        file_name=_checklist_md_filename(title),
                        mime="text/markdown",
                        width="stretch",
                        disabled=not has_content,
                        key=f"cl_dl_md_{cid}",
                    )
                with c_dl_html:
                    st.download_button(
                        "Скачать .html",
                        data=html_bytes,
                        file_name=_checklist_html_filename(title),
                        mime="text/html",
                        width="stretch",
                        disabled=not has_content,
                        key=f"cl_dl_html_{cid}",
                    )

        if mode == "Создать по задаче (Cursor)":
            with st.expander("Команда для чата Cursor (сгенерировать чек-лист по задаче)", expanded=False):
                cmd = CHECKLIST_CURSOR_TEMPLATE.format(
                    title=title.strip() or current.get("title") or "Без названия",
                    checklist_id=cid,
                    project=project,
                )
                st.code(cmd, language=None)
                st.download_button(
                    "Скачать команду (.txt)",
                    data=cmd.encode("utf-8"),
                    file_name="cursor_checklist_command.txt",
                    mime="text/plain",
                    width="stretch",
                    key=f"cl_dl_cmd_{cid}",
                )


def _render_postman_tab() -> None:
    try:
        collections = load_collections()
        checklists = load_checklists()
    except (OSError, json.JSONDecodeError) as exc:
        st.error(f"Не удалось загрузить данные: {exc}")
        return

    if "selected_collection_id" not in st.session_state:
        st.session_state.selected_collection_id = collections[0]["id"] if collections else None

    pending_mode = st.session_state.pop("postman_col_mode_pending", None)
    if pending_mode in ("Выбрать / Импорт JSON", "Создать новую"):
        st.session_state["postman_col_mode"] = pending_mode
        st.session_state["postman_col_mode__last"] = pending_mode
    if st.session_state.pop("pm_new_name_clear", False):
        st.session_state["pm_new_name"] = ""

    # Шаг 1. Коллекция Postman
    with st.container(border=True):
        st.markdown("**1. Коллекция Postman**")
        shell_flash = st.session_state.pop("pm_shell_flash", None)
        if isinstance(shell_flash, str) and shell_flash.strip():
            st.success(shell_flash, title="Коллекция создана")
        col_mode = _sticky_segmented_control(
            "Режим коллекции",
            options=["Выбрать / Импорт JSON", "Создать новую"],
            default="Выбрать / Импорт JSON",
            key="postman_col_mode",
            label_visibility="collapsed",
        )

        if col_mode == "Создать новую":
            create_err_slot = st.empty()
            c_name, c_btn = st.columns([3, 1], vertical_alignment="bottom")
            with c_name:
                new_name = st.text_input(
                    "Название новой коллекции",
                    placeholder="Например: UCP Auth API",
                    key="pm_new_name",
                )
            with c_btn:
                if st.button("Создать", type="primary", width="stretch"):
                    name = new_name.strip()
                    if not name:
                        create_err_slot.error("Введите название коллекции.")
                    elif _find_collection_by_name(collections, name) is not None:
                        create_err_slot.error(
                            f"Коллекция с названием «{name}» уже существует. Укажите другое название."
                        )
                    else:
                        new_item = {"id": new_collection_id(), "name": name, "checks": []}
                        collections.insert(0, new_item)
                        try:
                            save_collections(collections)
                            st.session_state.selected_collection_id = new_item["id"]
                            st.session_state["postman_col_mode_pending"] = "Выбрать / Импорт JSON"
                            st.session_state["pm_new_name_clear"] = True
                            st.session_state["pm_shell_flash"] = (
                                f"«{name}» сохранена и выбрана как текущая. "
                                "Дальше выберите чек-лист и нажмите «Создать Postman коллекцию»."
                            )
                            st.rerun()
                        except OSError as exc:
                            create_err_slot.error(f"Не удалось сохранить: {exc}")
        else:
            pending_del_id = st.session_state.pop("pm_pending_delete_id", None)
            if pending_del_id:
                target_del = _find_by_id(collections, pending_del_id)
                if target_del is not None:
                    del_name = str(target_del.get("name") or "Без названия")
                    collections = [c for c in collections if c.get("id") != pending_del_id]
                    try:
                        save_collections(collections)
                        st.session_state.selected_collection_id = collections[0]["id"] if collections else None
                        st.session_state["pm_shell_flash"] = f"Коллекция «{del_name}» удалена."
                        st.rerun()
                    except OSError as exc:
                        st.error(f"Не удалось удалить коллекцию: {exc}")

            labels = {c["id"]: c.get("name", "Без названия") for c in collections if c.get("id")}
            if labels:
                options = list(labels.keys())
                if st.session_state.selected_collection_id not in options:
                    st.session_state.selected_collection_id = options[0]
                st.session_state["pm_current_collection_select"] = st.session_state.selected_collection_id

                def _on_collection_select_change() -> None:
                    st.session_state.selected_collection_id = st.session_state.get("pm_current_collection_select")

                c_sel, c_del = st.columns([10, 1], vertical_alignment="bottom")
                with c_sel:
                    chosen_id = st.selectbox(
                        "Текущая коллекция",
                        options=options,
                        key="pm_current_collection_select",
                        format_func=lambda cid: labels[cid],
                        on_change=_on_collection_select_change,
                    )
                st.session_state.selected_collection_id = chosen_id
                current = _find_by_id(collections, chosen_id)
                request_count = len(current.get("checks") or []) if current else 0
                with c_del:
                    if st.button(
                        "",
                        icon=":material/delete:",
                        key=f"pm_del_col_btn_{chosen_id}",
                        help="Удалить текущую коллекцию",
                        width="stretch",
                    ):
                        _pm_delete_collection_dialog(chosen_id, labels[chosen_id], request_count)
                st.caption(f"Текущая коллекция: «{labels[chosen_id]}». Запросов: {request_count}.")
            else:
                st.info("Коллекций пока нет. Загрузите JSON ниже или создайте новую.")
                st.session_state.selected_collection_id = None

            import_ver = int(st.session_state.get("postman_import_ver", 0))

            pending_imp_action = st.session_state.pop("pm_pending_import_action", None)
            if pending_imp_action in ("replace", "new_version"):
                payload = st.session_state.pop("pm_pending_import_payload", None)
                if isinstance(payload, dict):
                    p_name = str(payload.get("name") or "Imported collection")
                    p_checks = payload.get("checks") if isinstance(payload.get("checks"), list) else []
                    p_doc = payload.get("doc")
                    try:
                        if pending_imp_action == "replace":
                            target_col = _find_by_id(collections, payload.get("target_id"))
                            if target_col is not None:
                                target_col["name"] = p_name
                                target_col["checks"] = p_checks
                                target_col["postman"] = p_doc
                                save_collections(collections)
                                st.session_state.selected_collection_id = target_col["id"]
                                st.session_state["postman_import_ver"] = import_ver + 1
                                st.session_state["pm_import_flash"] = (
                                    f"Коллекция «{p_name}» заменена ({len(p_checks)} запросов)."
                                )
                                st.rerun()
                        else:
                            ver_name = _next_collection_version_name(p_name, collections)
                            if isinstance(p_doc, dict) and isinstance(p_doc.get("info"), dict):
                                p_doc["info"]["name"] = ver_name
                            new_item = {
                                "id": new_collection_id(),
                                "name": ver_name,
                                "checks": p_checks,
                                "postman": p_doc,
                            }
                            collections.insert(0, new_item)
                            save_collections(collections)
                            st.session_state.selected_collection_id = new_item["id"]
                            st.session_state["postman_import_ver"] = import_ver + 1
                            st.session_state["pm_import_flash"] = (
                                f"Импортирована новая версия «{ver_name}» ({len(p_checks)} запросов)."
                            )
                            st.rerun()
                    except OSError as exc:
                        st.error(f"Не удалось сохранить: {exc}")

            import_flash = st.session_state.pop("pm_import_flash", None)
            if isinstance(import_flash, str) and import_flash.strip():
                st.success(import_flash, title="Импорт завершён", icon=":material/check_circle:")
                st.toast(import_flash, icon=":material/check_circle:")

            with st.expander(
                "Импорт готовой коллекции Postman (.json)",
                expanded=not collections,
                key=f"postman_import_expander_{import_ver}",
            ):
                st.markdown(
                    """
                    <style>
                    [data-testid="stFileUploader"] button[aria-label="Add files"] {
                        display: none !important;
                    }
                    </style>
                    """,
                    unsafe_allow_html=True,
                )
                uploaded = st.file_uploader(
                    "JSON коллекции Postman v2.1",
                    type=["json"],
                    accept_multiple_files=False,
                    key=f"postman_import_file_{import_ver}",
                )
                b_new, b_rep = st.columns(2)
                with b_new:
                    do_import = st.button("Импортировать как новую", width="stretch")
                with b_rep:
                    do_replace = st.button(
                        "Заменить текущую",
                        width="stretch",
                        disabled=not st.session_state.selected_collection_id,
                    )
                if do_import or do_replace:
                    if uploaded is None:
                        st.error("Выберите JSON-файл коллекции.")
                    else:
                        try:
                            raw_text = uploaded.getvalue().decode("utf-8-sig")
                            imp_name, imp_checks, imp_doc = parse_postman_collection(json.loads(raw_text))
                        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
                            st.error(f"Ошибка импорта: {exc}")
                        else:
                            try:
                                if do_replace:
                                    cur = _find_by_id(collections, st.session_state.selected_collection_id)
                                    if cur:
                                        cur["name"] = imp_name
                                        cur["checks"] = imp_checks
                                        cur["postman"] = imp_doc
                                        save_collections(collections)
                                        st.session_state["postman_import_ver"] = import_ver + 1
                                        st.session_state["pm_import_flash"] = (
                                            f"Коллекция заменена: «{imp_name}» ({len(imp_checks)} запросов)."
                                        )
                                        st.rerun()
                                else:
                                    existing_col = _find_collection_by_name(collections, imp_name)
                                    if existing_col is not None:
                                        st.session_state["pm_pending_import_payload"] = {
                                            "target_id": existing_col["id"],
                                            "name": imp_name,
                                            "checks": imp_checks,
                                            "doc": imp_doc,
                                        }
                                        next_ver_name = _next_collection_version_name(imp_name, collections)
                                        _pm_import_duplicate_dialog(imp_name, next_ver_name)
                                    else:
                                        new_item = {
                                            "id": new_collection_id(),
                                            "name": imp_name,
                                            "checks": imp_checks,
                                            "postman": imp_doc,
                                        }
                                        collections.insert(0, new_item)
                                        save_collections(collections)
                                        st.session_state.selected_collection_id = new_item["id"]
                                        st.session_state["postman_import_ver"] = import_ver + 1
                                        st.session_state["pm_import_flash"] = (
                                            f"Импортирована коллекция «{imp_name}» ({len(imp_checks)} запросов)."
                                        )
                                        st.rerun()
                            except OSError as exc:
                                st.error(f"Не удалось сохранить: {exc}")

    collection = _find_by_id(collections, st.session_state.selected_collection_id)
    if not collection:
        return

    checks: list[dict[str, Any]] = collection.setdefault("checks", [])
    collection_name = str(collection.get("name") or "UCP Collection")

    # Шаг 2. Чек-лист и правки
    with st.container(border=True):
        st.markdown("**2. Чек-лист для генерации или правок**")
        source_mode = _sticky_segmented_control(
            "Источник чек-листа",
            options=["Из сохранённых", "Вставить свой без формата"],
            default="Из сохранённых" if checklists else "Вставить свой без формата",
            key=f"pm_src_{collection['id']}",
            label_visibility="collapsed",
        )

        selected_cl_id: str | None = None
        draft_text = str(collection.get("checklist_draft") or "")

        approved_checklists = [c for c in checklists if c.get("id") and bool(c.get("approved"))]
        if source_mode == "Из сохранённых":
            if not approved_checklists:
                st.info("Подтверждённых чек-листов пока нет. Отметьте чек-лист как «Подтверждён» на вкладке «Чек-листы» или вставьте текст без формата.")
            else:
                cl_ids = [c["id"] for c in approved_checklists]
                cl_labels = {
                    c["id"]: f"[{c.get('project', 'UCP')}] {c.get('title', 'Без названия')}"
                    for c in approved_checklists
                }
                default_cl = st.session_state.get("postman_checklist_id")
                idx = cl_ids.index(default_cl) if default_cl in cl_ids else 0
                selected_cl_id = st.selectbox(
                    "Выберите подтверждённый чек-лист",
                    options=cl_ids,
                    index=idx,
                    format_func=lambda cid: cl_labels[cid],
                )
                st.session_state.postman_checklist_id = selected_cl_id
                chosen_cl = _find_by_id(approved_checklists, selected_cl_id)
                if chosen_cl:
                    preview_text = str(
                        chosen_cl.get("content")
                        or chosen_cl.get("manual_content")
                        or chosen_cl.get("task_input")
                        or ""
                    ).strip()
                    if preview_text:
                        with st.expander("Посмотреть текст выбранного чек-листа", expanded=False):
                            _render_checklist_preview(
                                str(chosen_cl.get("title") or "Чек-лист"),
                                preview_text,
                            )
        else:
            draft_text = st.text_area(
                "Свой чек-лист (без формата)",
                value=str(collection.get("checklist_draft") or ""),
                height=160,
                key=f"pm_draft_{collection['id']}",
                placeholder="Вставьте любой список проверок, требования или заметки…",
            )
            if st.button("Сохранить текст чек-листа", width="content", key=f"pm_save_draft_{collection['id']}"):
                collection["checklist_draft"] = draft_text
                try:
                    save_collections(collections)
                    st.success("Текст сохранён в collections.json.")
                except OSError as exc:
                    st.error(f"Не удалось сохранить: {exc}")

        checklist_text, checklist_source_desc = _checklist_text_for_postman(
            source_mode,
            approved_checklists,
            selected_cl_id,
            draft_text,
        )

        clear_ids = st.session_state.get("pm_edits_clear_ids")
        if isinstance(clear_ids, set) and str(collection["id"]) in clear_ids:
            clear_ids.discard(str(collection["id"]))
            st.session_state[f"pm_edits_{collection['id']}"] = ""

        edits_text = st.text_area(
            "Дополнительные правки / пожелания (необязательно)",
            value=str(collection.get("pending_edits") or ""),
            height=90,
            key=f"pm_edits_{collection['id']}",
            placeholder="Например: добавь проверку refresh_token и негативный кейс с истёкшим токеном в папку Auth",
        )
        if edits_text != str(collection.get("pending_edits") or ""):
            collection["pending_edits"] = edits_text
            try:
                save_collections(collections)
            except OSError:
                pass

    # Шаг 3. Создание коллекции и экспорт
    with st.container(border=True):
        st.markdown("**3. Создание коллекции и экспорт**")
        flash = st.session_state.pop("pm_agent_flash", None)
        if isinstance(flash, tuple) and len(flash) == 2:
            kind, message = flash
            if kind == "success":
                st.success(message)
            elif kind == "warning":
                st.warning(message)
            else:
                st.error(message)

        edits_block = edits_text.strip() or "<допиши сюда, что изменить или добавить; если блок пустой — обнови коллекцию по чек-листу>"
        cursor_cmd = _postman_run_prompt(
            collection_name,
            str(collection["id"]),
            checklist_source_desc,
            checklist_text or "<текст чек-листа пуст>",
            edits_block,
            include_checklist_text=False,
        )
        can_generate = bool(checklist_text.strip())
        st.caption("Выберите чек-лист и нажмите «Создать Postman коллекцию» — агент Cursor соберёт запросы и запишет их в коллекцию.")
        pending_action = st.session_state.pop("pm_pending_gen_action", None)
        if (
            isinstance(pending_action, tuple)
            and len(pending_action) == 2
            and pending_action[1] == collection["id"]
        ):
            _execute_postman_generation(
                collections,
                collection,
                source_mode=source_mode,
                draft_text=draft_text,
                edits_text=edits_text,
                checklist_source_desc=checklist_source_desc,
                checklist_text=checklist_text,
                as_new_version=(pending_action[0] == "new_version"),
            )

        download_reason = _collection_download_block_reason(collection, checks)
        collection_ready = not download_reason
        c_gen, c_dl_json = st.columns(2)
        with c_gen:
            if st.button(
                "Создать Postman коллекцию",
                type="primary",
                width="stretch",
                key=f"pm_gen_{collection['id']}",
                icon=":material/smart_toy:",
                disabled=not can_generate,
            ):
                if checks:
                    next_ver_name = _next_collection_version_name(collection_name, collections)
                    _pm_resave_dialog(
                        str(collection["id"]),
                        collection_name,
                        len(checks),
                        next_ver_name,
                    )
                else:
                    _execute_postman_generation(
                        collections,
                        collection,
                        source_mode=source_mode,
                        draft_text=draft_text,
                        edits_text=edits_text,
                        checklist_source_desc=checklist_source_desc,
                        checklist_text=checklist_text,
                        as_new_version=False,
                    )
        with c_dl_json:
            try:
                export_payload = export_postman_payload(collection, checks) if collection_ready else {}
                export_bytes = json.dumps(export_payload, ensure_ascii=False, indent=2).encode("utf-8")
                st.download_button(
                    "Скачать Postman Collection v2.1 (.json)",
                    data=export_bytes,
                    file_name=f"{_safe_filename(collection_name, 'collection')}_postman.json",
                    mime="application/json",
                    width="stretch",
                    disabled=not collection_ready,
                    help=download_reason or None,
                    key=f"pm_dl_json_{collection['id']}",
                )
            except (json.JSONDecodeError, ValueError) as exc:
                st.error(f"Ошибка экспорта: {exc}")

        if not can_generate:
            st.caption("Сначала выберите подтверждённый чек-лист или вставьте свой текст.")
        if download_reason:
            st.info(download_reason)

        with st.expander(f"Запросы в коллекции ({len(checks)})", expanded=False):
            if not checks:
                st.caption("Запросов пока нет. Импортируйте JSON или нажмите «Создать Postman коллекцию».")
            else:
                request_tree = _build_postman_request_tree(collection, checks)
                _render_postman_request_tree(request_tree, collection, collections, checks)

        with st.expander("Команда для чата Cursor (собрать коллекцию по чек-листу)", expanded=False):
            st.code(cursor_cmd, language=None)
            st.download_button(
                "Скачать команду (.txt)",
                data=cursor_cmd.encode("utf-8"),
                file_name="ucp_cursor_postman_command.txt",
                mime="text/plain",
                width="stretch",
                key=f"pm_dl_cmd_{collection['id']}",
            )


def _next_collection_version_name(base_name: str, collections: list[dict[str, Any]]) -> str:
    clean = str(base_name or "Коллекция").strip() or "Коллекция"
    match = re.match(r"^(.*?)\s+[vV](\d+)$", clean)
    if match:
        root_name = match.group(1).strip() or "Коллекция"
        current_ver = int(match.group(2))
    else:
        root_name = clean
        current_ver = 1

    existing = {
        str(item.get("name") or "").strip().lower()
        for item in collections
        if isinstance(item, dict)
    }
    ver = max(current_ver + 1, 2)
    while f"{root_name} v{ver}".lower() in existing:
        ver += 1
    return f"{root_name} v{ver}"


def _find_collection_by_name(
    collections: list[dict[str, Any]],
    name: str,
) -> dict[str, Any] | None:
    target = str(name or "").strip().lower()
    if not target:
        return None
    for item in collections:
        if isinstance(item, dict) and str(item.get("name") or "").strip().lower() == target:
            return item
    return None


@st.dialog("Коллекция уже существует")
def _pm_import_duplicate_dialog(existing_name: str, next_version_name: str) -> None:
    st.write(
        f"Коллекция с названием **{existing_name}** уже существует. "
        "Заменить её или сохранить как новую версию?"
    )
    _wrap_dialog_buttons()
    c1, c2, c3 = st.columns(3)
    with c1:
        if st.button("Заменить", type="primary", width="stretch", key="pm_imp_dup_replace"):
            st.session_state["pm_pending_import_action"] = "replace"
            st.rerun()
    with c2:
        if st.button(f"Новая ({next_version_name})", width="stretch", key="pm_imp_dup_new"):
            st.session_state["pm_pending_import_action"] = "new_version"
            st.rerun()
    with c3:
        if st.button("Отмена", width="stretch", key="pm_imp_dup_cancel"):
            st.session_state.pop("pm_pending_import_payload", None)
            st.rerun()


def _wrap_dialog_buttons() -> None:
    st.markdown(
        """
        <style>
        div[role="dialog"] button p {
            white-space: normal !important;
            overflow: visible !important;
            text-overflow: clip !important;
            line-height: 1.25 !important;
            text-align: center;
        }
        div[role="dialog"] button {
            min-height: 3rem !important;
            height: auto !important;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )


@st.dialog("Удалить коллекцию")
def _pm_delete_collection_dialog(collection_id: str, collection_name: str, checks_count: int) -> None:
    st.write(
        f"Удалить коллекцию **{collection_name}** (запросов: {checks_count})? "
        "Действие нельзя отменить."
    )
    c1, c2 = st.columns(2)
    with c1:
        if st.button(
            "Удалить",
            type="primary",
            width="stretch",
            key=f"pm_del_col_confirm_{collection_id}",
        ):
            st.session_state.pm_pending_delete_id = collection_id
            st.rerun()
    with c2:
        if st.button("Отмена", width="stretch", key=f"pm_del_col_cancel_{collection_id}"):
            st.rerun()


@st.dialog("Пересохранить коллекцию")
def _pm_resave_dialog(
    collection_id: str,
    collection_name: str,
    checks_count: int,
    next_version_name: str,
) -> None:
    st.write(
        f"В коллекции **{collection_name}** уже есть запросы ({checks_count}). "
        "Как сохранить новый результат?"
    )
    _wrap_dialog_buttons()
    c1, c2, c3 = st.columns(3)
    with c1:
        if st.button(
            "Заменить текущую",
            type="primary",
            width="stretch",
            key=f"pm_dlg_replace_{collection_id}",
        ):
            st.session_state.pm_pending_gen_action = ("replace", collection_id)
            st.rerun()
    with c2:
        if st.button(
            f"Новая ({next_version_name})",
            width="stretch",
            key=f"pm_dlg_new_{collection_id}",
        ):
            st.session_state.pm_pending_gen_action = ("new_version", collection_id)
            st.rerun()
    with c3:
        if st.button("Отмена", width="stretch", key=f"pm_dlg_cancel_{collection_id}"):
            st.rerun()


def _execute_postman_generation(
    collections: list[dict[str, Any]],
    collection: dict[str, Any],
    *,
    source_mode: str,
    draft_text: str,
    edits_text: str,
    checklist_source_desc: str,
    checklist_text: str,
    as_new_version: bool,
) -> None:
    if as_new_version:
        new_name = _next_collection_version_name(str(collection.get("name") or "Коллекция"), collections)
        target = copy.deepcopy(collection)
        target["id"] = new_collection_id()
        target["name"] = new_name
        target["checks"] = []
        target.pop("postman", None)
        target.pop("export_path", None)
        collections.append(target)
        st.session_state.selected_collection_id = target["id"]
    else:
        target = collection

    if source_mode != "Из сохранённых":
        target["checklist_draft"] = draft_text
    target["pending_edits"] = edits_text

    try:
        save_collections(collections)
    except OSError as exc:
        st.error(f"Не удалось сохранить чек-лист и правки: {exc}")
        return

    edits_block = edits_text.strip() or "<допиши сюда, что изменить или добавить; если блок пустой — обнови коллекцию по чек-листу>"
    run_cmd = _postman_run_prompt(
        str(target.get("name") or "Коллекция"),
        str(target["id"]),
        checklist_source_desc,
        checklist_text or "<текст чек-листа пуст>",
        edits_block,
    )
    with st.status("Агент Cursor собирает Postman коллекцию…", expanded=True) as status_box:
        ok, agent_output = _run_cursor_postman_agent(run_cmd, str(target["id"]))
        if ok:
            status_box.update(label="Агент завершил работу", state="complete")
        else:
            status_box.update(label="Не удалось создать коллекцию", state="error")
    if not ok:
        st.error(agent_output or "Не удалось создать коллекцию.")
        return

    try:
        collections = load_collections()
        refreshed = _find_by_id(collections, target["id"])
        if refreshed is None:
            raise ValueError("Коллекция не найдена после работы агента.")
        target_name = str(target.get("name") or refreshed.get("name") or "Коллекция")
        refreshed["name"] = target_name
        postman_doc = refreshed.get("postman")
        if isinstance(postman_doc, dict) and isinstance(postman_doc.get("info"), dict):
            postman_doc["info"]["name"] = target_name
        _sync_collection_requests(refreshed)
        refreshed["pending_edits"] = ""
        if as_new_version:
            orig = _find_by_id(collections, collection["id"])
            if orig is not None:
                orig["pending_edits"] = ""
        save_collections(collections)
        ready_checks = refreshed.get("checks") if isinstance(refreshed.get("checks"), list) else []
        block_reason = _collection_download_block_reason(refreshed, ready_checks)
        if not block_reason:
            _write_collection_export(refreshed, ready_checks)
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        st.error(f"Агент завершил работу, но коллекцию не удалось сохранить: {exc}")
    else:
        st.session_state.selected_collection_id = target["id"]
        st.session_state["pm_edits_clear_ids"] = {str(collection["id"]), str(target["id"])}
        if block_reason:
            st.session_state.pm_agent_flash = (
                "warning",
                "Агент завершил работу, но готовая коллекция не найдена. Проверьте чек-лист и повторите запуск.",
            )
        else:
            action_note = f"Создана новая версия «{target_name}»" if as_new_version else "Коллекция обновлена"
            st.session_state.pm_agent_flash = (
                "success",
                f"{action_note}: {len(ready_checks)} запросов. Можно скачать JSON.",
            )
        st.rerun()


def _add_check_to_folder_tree(
    root_children: list[dict[str, Any]],
    folder_parts: list[str],
    check: dict[str, Any],
) -> None:
    current_children = root_children
    path_parts: list[str] = []
    for part in folder_parts:
        path_parts.append(part)
        folder_path = " / ".join(path_parts)
        existing = next(
            (n for n in current_children if n.get("type") == "folder" and n.get("name") == part),
            None,
        )
        if existing is None:
            existing = {
                "type": "folder",
                "name": part,
                "path": folder_path,
                "children": [],
            }
            current_children.append(existing)
        current_children = existing["children"]
    current_children.append({"type": "request", "check": check})


def _build_postman_request_tree(
    collection: dict[str, Any],
    checks: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    checks_by_id: dict[str, dict[str, Any]] = {}
    for idx, check in enumerate(checks):
        cid = str(check.get("id") or idx)
        checks_by_id[cid] = check

    placed_ids: set[str] = set()

    def _walk_items(items: Any, parent_path: str = "") -> list[dict[str, Any]]:
        nodes: list[dict[str, Any]] = []
        if not isinstance(items, list):
            return nodes
        for pos, item in enumerate(items):
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "Папка").strip() or "Папка"
            nested = item.get("item")
            has_request = isinstance(item.get("request"), dict)
            if isinstance(nested, list) and not has_request:
                folder_path = f"{parent_path}/{pos}:{name}" if parent_path else f"{pos}:{name}"
                children = _walk_items(nested, folder_path)
                if children:
                    nodes.append(
                        {
                            "type": "folder",
                            "name": name,
                            "path": folder_path,
                            "children": children,
                        }
                    )
                continue
            if has_request:
                cid = str(item.get("_ucp_id") or "")
                check = checks_by_id.get(cid)
                if check is not None and cid not in placed_ids:
                    placed_ids.add(cid)
                    nodes.append({"type": "request", "check": check})
                if isinstance(nested, list):
                    folder_path = f"{parent_path}/{pos}:{name}" if parent_path else f"{pos}:{name}"
                    children = _walk_items(nested, folder_path)
                    if children:
                        nodes.append(
                            {
                                "type": "folder",
                                "name": name,
                                "path": folder_path,
                                "children": children,
                            }
                        )
        return nodes

    tree: list[dict[str, Any]] = []
    postman = collection.get("postman")
    if isinstance(postman, dict) and isinstance(postman.get("item"), list):
        tree = _walk_items(postman.get("item"))

    for idx, check in enumerate(checks):
        cid = str(check.get("id") or idx)
        if cid in placed_ids:
            continue
        folder_str = str(check.get("folder") or "").strip()
        parts = [p.strip() for p in folder_str.split("/") if p.strip()] if folder_str else []
        _add_check_to_folder_tree(tree, parts, check)

    return tree


def _count_tree_requests(nodes: list[dict[str, Any]]) -> tuple[int, int]:
    checked_count = 0
    total_count = 0
    for node in nodes:
        if node.get("type") == "request":
            total_count += 1
            if bool(node["check"].get("is_checked")):
                checked_count += 1
        elif node.get("type") == "folder":
            sub_checked, sub_total = _count_tree_requests(node.get("children") or [])
            checked_count += sub_checked
            total_count += sub_total
    return checked_count, total_count


def _render_postman_request_tree(
    nodes: list[dict[str, Any]],
    collection: dict[str, Any],
    collections: list[dict[str, Any]],
    checks: list[dict[str, Any]],
    depth: int = 0,
) -> None:
    col_id = str(collection.get("id") or "col")
    indent_ratio = min(depth, 6) * 0.35

    for node in nodes:
        if node.get("type") == "folder":
            folder_path = str(node.get("path") or node.get("name") or "")
            state_key = f"pm_fld_open_{col_id}_{folder_path}"
            is_open = bool(st.session_state.get(state_key, False))
            _, total_cnt = _count_tree_requests(node.get("children") or [])
            arrow_icon = ":material/keyboard_arrow_down:" if is_open else ":material/keyboard_arrow_right:"
            folder_icon = ":material/folder_open:" if is_open else ":material/folder:"
            btn_label = f"{folder_icon} {node.get('name', 'Папка')} ({total_cnt})"

            if depth > 0:
                _, c_fld = st.columns([indent_ratio, 7], vertical_alignment="center")
                with c_fld:
                    clicked = st.button(
                        btn_label,
                        icon=arrow_icon,
                        key=f"pm_fld_btn_{col_id}_{folder_path}",
                        type="tertiary",
                    )
            else:
                clicked = st.button(
                    btn_label,
                    icon=arrow_icon,
                    key=f"pm_fld_btn_{col_id}_{folder_path}",
                    type="tertiary",
                )

            if clicked:
                st.session_state[state_key] = not is_open
                st.rerun()

            if is_open:
                _render_postman_request_tree(
                    node.get("children") or [],
                    collection,
                    collections,
                    checks,
                    depth=depth + 1,
                )
        elif node.get("type") == "request":
            check = node["check"]
            check_id = str(check.get("id") or "")
            method = str(check.get("method") or "GET").upper()
            label = f"**{method}** · {check.get('title', 'Без названия')}"

            if depth > 0:
                _, r1 = st.columns([indent_ratio, 7], vertical_alignment="center")
                with r1:
                    st.markdown(label)
            else:
                st.markdown(label)


_ISSUE_EDITOR_FIELDS = ("kind", "scope", "project", "title", "raw_input", "formatted_text")
_ISSUE_EDITOR_KEY_NAMES = (
    "kind",
    "scope",
    "proj",
    "title",
    "raw",
    "fmt",
    "last_raw",
    "prev_kind",
    "pending_title",
    "pending_fmt",
)


def _blank_issue_draft() -> dict[str, Any]:
    return {
        "id": new_issue_id(),
        "kind": "Баг",
        "scope": "[Back]",
        "project": "UCP",
        "title": "",
        "raw_input": "",
        "formatted_text": "",
        "updated_at": "",
    }


def _issue_base_values(record: dict[str, Any]) -> dict[str, str]:
    """Значения записи в том виде, в котором они сохранены."""
    kind = record.get("kind")
    scope = record.get("scope")
    project = record.get("project")
    title = _clean_issue_title(str(record.get("title") or ""))
    formatted = str(record.get("formatted_text") or "")
    if title and formatted.strip():
        formatted = _sync_title_in_markdown(scope if scope in ("[Back]", "[Front]") else "[Back]", title, formatted)
    return {
        "kind": kind if kind in ("Баг", "Задача") else "Баг",
        "scope": scope if scope in ("[Back]", "[Front]") else "[Back]",
        "project": project if project in PROJECTS else "UCP",
        "title": title,
        "raw_input": str(record.get("raw_input") or ""),
        "formatted_text": formatted,
    }


def _issue_editor_values(iid: str, base: dict[str, str]) -> dict[str, str]:
    """Текущие значения редактора (виджеты в session_state)."""
    title = _clean_issue_title(str(st.session_state.get(f"iss_title_{iid}", base["title"]) or ""))
    formatted = str(st.session_state.get(f"iss_fmt_{iid}", base["formatted_text"]) or "")
    scope = st.session_state.get(f"iss_scope_{iid}") or base["scope"]
    if title and formatted.strip():
        formatted = _sync_title_in_markdown(scope, title, formatted)
    return {
        "kind": st.session_state.get(f"iss_kind_{iid}") or base["kind"],
        "scope": scope,
        "project": st.session_state.get(f"iss_proj_{iid}") or base["project"],
        "title": title,
        "raw_input": str(st.session_state.get(f"iss_raw_{iid}", base["raw_input"]) or ""),
        "formatted_text": formatted,
    }


_ISSUE_FIELD_LABELS = {
    "kind": "тип",
    "scope": "область",
    "project": "проект",
    "title": "заголовок",
    "raw_input": "описание",
    "formatted_text": "готовый текст",
}


def _issue_changed_labels(base: dict[str, str], values: dict[str, str]) -> list[str]:
    return [label for key, label in _ISSUE_FIELD_LABELS.items() if values[key].strip() != base[key].strip()]


def _issue_has_unsaved(record: dict[str, Any]) -> bool:
    iid = str(record.get("id") or "")
    base = _issue_base_values(record)
    values = _issue_editor_values(iid, base)
    return any(values[field].strip() != base[field].strip() for field in _ISSUE_EDITOR_FIELDS)


def _set_active_tab(name: str) -> None:
    st.session_state["qa_active_tab"] = name
    st.session_state["qa_active_tab__last"] = name
    st.session_state["qa_prev_tab"] = name


def _discard_issue_editor_state(iid: str | None) -> None:
    """Сбрасывает виджеты редактора, чтобы запись загрузилась из сохранённых данных."""
    if not iid:
        return
    for name in _ISSUE_EDITOR_KEY_NAMES:
        st.session_state.pop(f"iss_{name}_{iid}", None)
    for name in ("kind", "scope"):
        st.session_state.pop(f"iss_{name}_{iid}__last", None)
    st.session_state.pop(f"iss_agent_log_{iid}", None)


def _apply_issue_target(target: tuple[str, Any]) -> None:
    kind, value = target
    if kind == "draft":
        st.session_state["draft_issue"] = _blank_issue_draft()
    elif kind == "issue":
        st.session_state.pop("draft_issue", None)
        st.session_state.selected_issue_id = value
    elif kind == "tab":
        st.session_state.pop("draft_issue", None)
        _set_active_tab(value)


def _persist_issue_values(issues: list[dict[str, Any]], record: dict[str, Any], is_draft: bool, values: dict[str, str]) -> bool:
    effective = _resolve_issue_title(values["title"], values["formatted_text"])
    if _validate_issue_by_rules(values["kind"], values["scope"], effective, values["formatted_text"]):
        return False
    record.update(
        {
            "kind": values["kind"],
            "scope": values["scope"],
            "project": values["project"],
            "title": effective,
            "raw_input": values["raw_input"],
            "formatted_text": _sync_title_in_markdown(values["scope"], effective, values["formatted_text"]),
            "updated_at": _now_label(),
        }
    )
    if is_draft and not any(item.get("id") == record.get("id") for item in issues):
        issues.insert(0, record)
    save_issues(issues)
    return True


def _save_active_issue() -> bool:
    try:
        issues = load_issues()
        draft = st.session_state.get("draft_issue")
        if isinstance(draft, dict):
            record, is_draft = draft, True
        else:
            record, is_draft = _find_by_id(issues, st.session_state.get("selected_issue_id")), False
        if record is None:
            return False
        values = _issue_editor_values(str(record["id"]), _issue_base_values(record))
        return _persist_issue_values(issues, record, is_draft, values)
    except (OSError, json.JSONDecodeError):
        return False


@st.dialog("Несохранённые изменения")
def _unsaved_changes_dialog() -> None:
    st.write("Вы выходите без сохранения. Хотите выйти или сохранить?")
    c_out, c_save, c_stay = st.columns(3)
    with c_out:
        if st.button("Выйти без сохранения", width="stretch", key="iss_leave_discard"):
            st.session_state["iss_leave_decision"] = "discard"
            st.rerun()
    with c_save:
        if st.button("Сохранить", type="primary", width="stretch", key="iss_leave_save"):
            st.session_state["iss_leave_decision"] = "save"
            st.rerun()
    with c_stay:
        if st.button("Остаться", width="stretch", key="iss_leave_stay"):
            st.session_state["iss_leave_decision"] = "stay"
            st.rerun()


def _nav_or_confirm(target: tuple[str, Any], active_record: dict[str, Any] | None) -> bool:
    """True — можно перейти сразу; False — открыто окно подтверждения."""
    if active_record is None:
        return True
    if target == ("issue", active_record.get("id")):
        return True
    if _issue_has_unsaved(active_record):
        st.session_state["iss_nav_target"] = target
        _unsaved_changes_dialog()
        return False
    return True


def _handle_unsaved_decision() -> None:
    """Обрабатывает выбор в окне «Несохранённые изменения» до отрисовки виджетов."""
    decision = st.session_state.pop("iss_leave_decision", None)
    target = st.session_state.pop("iss_nav_target", None)
    if not decision or not target:
        return
    if decision == "stay":
        if target[0] == "tab":
            _set_active_tab(TABS[2])
        return
    if decision == "save" and not _save_active_issue():
        st.session_state["iss_agent_flash"] = (
            "warning",
            "Не сохранено: шаблон не заполнен по правилам. Исправьте запись.",
        )
        if target[0] == "tab":
            _set_active_tab(TABS[2])
        return
    draft = st.session_state.get("draft_issue")
    old_iid = draft.get("id") if isinstance(draft, dict) else st.session_state.get("selected_issue_id")
    _discard_issue_editor_state(old_iid)
    _apply_issue_target(target)


def _render_issues_tab() -> None:
    try:
        issues = load_issues()
    except (OSError, json.JSONDecodeError) as exc:
        st.error(f"Не удалось загрузить задачи и баги: {exc}")
        return

    renamed = False
    for item in issues:
        title = str(item.get("title") or "")
        match = _AUTO_ISSUE_TITLE.search(title)
        if not match:
            continue
        if not str(item.get("updated_at") or "").strip():
            item["updated_at"] = match.group(0).strip(" ()")
        cleaned = _AUTO_ISSUE_TITLE.sub("", title).strip() or "Новая запись"
        item["title"] = cleaned
        st.session_state.pop(f"iss_title_{item.get('id')}", None)
        renamed = True
    if renamed:
        try:
            save_issues(issues)
        except OSError as exc:
            st.error(f"Не удалось обновить названия: {exc}")

    if "selected_issue_id" not in st.session_state:
        st.session_state.selected_issue_id = issues[0]["id"] if issues else None

    col_list, col_editor = st.columns([1, 2], gap="large")
    draft_issue = st.session_state.get("draft_issue")
    is_draft = isinstance(draft_issue, dict)
    active_record = draft_issue if is_draft else _find_by_id(issues, st.session_state.get("selected_issue_id"))

    with col_list:
        st.markdown("**Сохранённые задачи и баги**")
        if st.button("+ Новая задача / баг", width="stretch", type="primary"):
            if _nav_or_confirm(("draft", None), active_record):
                _apply_issue_target(("draft", None))
                st.rerun()

        if not issues and not is_draft:
            st.info("Записей пока нет. Нажмите «+ Новая задача / баг».")
        else:
            ids = [i["id"] for i in issues if i.get("id")]
            if ids and st.session_state.selected_issue_id not in ids:
                st.session_state.selected_issue_id = ids[0]

            st.html(ISSUE_PREVIEW_CSS)
            if is_draft:
                draft_id = str(draft_issue.get("id") or "draft")
                draft_is_bug = str(draft_issue.get("kind") or "Баг") == "Баг"
                draft_mark = ":red[:material/bug_report:]" if draft_is_bug else ":green[:material/task_alt:]"
                draft_title = _clean_issue_title(str(draft_issue.get("title") or "")) or "Новая задача"
                _, c_d_icon, c_d_open = st.columns([1, 1, 8], vertical_alignment="center")
                with c_d_icon:
                    st.markdown(draft_mark)
                with c_d_open:
                    st.button(
                        draft_title,
                        key=f"iss_open_draft_{draft_id}",
                        type="primary",
                        width="stretch",
                    )

            selected_for_delete: list[str] = []
            for item in issues:
                item_id = item.get("id")
                if not item_id:
                    continue
                is_active = (not is_draft) and (item_id == st.session_state.selected_issue_id)
                is_bug = str(item.get("kind") or "Баг") == "Баг"
                kind_mark = ":red[:material/bug_report:]" if is_bug else ":green[:material/task_alt:]"
                kind_name = "баг" if is_bug else "задача"
                item_title = _clean_issue_title(str(item.get("title") or "")) or "Новая запись"
                label = f"{item.get('scope', '[Back]')} {item_title}"
                c_chk, c_icon, c_open = st.columns([1, 1, 8], vertical_alignment="center")
                with c_chk:
                    if st.checkbox(
                        f"Выбрать {kind_name}: {label}",
                        key=f"iss_del_chk_{item_id}",
                        label_visibility="collapsed",
                    ):
                        selected_for_delete.append(item_id)
                with c_icon:
                    st.markdown(kind_mark)
                with c_open:
                    if st.button(
                        label,
                        key=f"iss_open_{item_id}",
                        type="primary" if is_active else "secondary",
                        help=label if len(label) > 45 else None,
                        width="stretch",
                    ):
                        if _nav_or_confirm(("issue", item_id), active_record):
                            _apply_issue_target(("issue", item_id))
                            st.rerun()

            delete_label = (
                f"Удалить выбранные ({len(selected_for_delete)})"
                if selected_for_delete
                else "Удалить выбранные"
            )
            if st.button(
                delete_label,
                width="stretch",
                disabled=not selected_for_delete,
                key="iss_del_selected_btn",
            ):
                to_delete = set(selected_for_delete)
                issues = [i for i in issues if i.get("id") not in to_delete]
                for deleted_id in to_delete:
                    st.session_state.pop(f"iss_del_chk_{deleted_id}", None)
                try:
                    save_issues(issues)
                    if st.session_state.selected_issue_id in to_delete:
                        st.session_state.selected_issue_id = issues[0]["id"] if issues else None
                    st.rerun()
                except OSError as exc:
                    st.error(f"Не удалось удалить: {exc}")

    with col_editor:
        current = draft_issue if is_draft else _find_by_id(issues, st.session_state.selected_issue_id)
        if not current:
            st.info("Выберите запись слева или создайте новую.")
            return

        iid = current["id"]
        st.session_state["iss_dirty"] = _issue_has_unsaved(current)
        saved_at = str(current.get("updated_at") or "").strip()
        if is_draft:
            st.caption("Черновик (не сохранён)")
        elif saved_at:
            st.caption(f"Сохранено: {saved_at}")
        c1, c2, c3 = st.columns(3)
        with c1:
            kind = _sticky_segmented_control(
                "Тип",
                options=["Баг", "Задача"],
                default=current.get("kind") if current.get("kind") in ("Баг", "Задача") else "Баг",
                key=f"iss_kind_{iid}",
            )
        with c2:
            scope = _sticky_segmented_control(
                "Область",
                options=["[Back]", "[Front]"],
                default=current.get("scope") if current.get("scope") in ("[Back]", "[Front]") else "[Back]",
                key=f"iss_scope_{iid}",
            )
        with c3:
            proj_idx = PROJECTS.index(current["project"]) if current.get("project") in PROJECTS else 0
            project = st.selectbox("Проект", PROJECTS, index=proj_idx, key=f"iss_proj_{iid}")

        skill_name = _issue_skill_name(kind)

        prev_kind_key = f"iss_prev_kind_{iid}"
        saved_kind = current.get("kind") if current.get("kind") in ("Баг", "Задача") else "Баг"
        if prev_kind_key not in st.session_state:
            st.session_state[prev_kind_key] = kind
        elif st.session_state[prev_kind_key] != kind:
            st.session_state[prev_kind_key] = kind
            if kind == saved_kind:
                st.session_state[f"iss_fmt_{iid}"] = str(current.get("formatted_text") or "")
            else:
                st.session_state[f"iss_fmt_{iid}"] = ""

        save_note = None
        flash = st.session_state.pop("iss_agent_flash", None)
        if isinstance(flash, tuple) and len(flash) == 2:
            flash_kind, flash_message = flash
            if flash_kind == "success":
                save_note = flash_message
            elif flash_kind == "hint":
                st.markdown(f":red[{flash_message}]")
            elif flash_kind == "warning":
                st.warning(flash_message)
            else:
                st.error(flash_message)
        pending_title = st.session_state.pop(f"iss_pending_title_{iid}", None)
        if pending_title is not None:
            st.session_state[f"iss_title_{iid}"] = pending_title
        pending_fmt = st.session_state.pop(f"iss_pending_fmt_{iid}", None)
        if pending_fmt is not None:
            st.session_state[f"iss_fmt_{iid}"] = pending_fmt
        title = st.text_input(
            "Заголовок",
            value=str(current.get("title") or ""),
            key=f"iss_title_{iid}",
            placeholder="Например: 500 ошибка при передаче пустого параметра limit в GET /orders",
        )

        raw_key = f"iss_raw_{iid}"
        last_raw_key = f"iss_last_raw_{iid}"
        if last_raw_key not in st.session_state:
            st.session_state[last_raw_key] = str(current.get("raw_input") or "")

        raw_input = st.text_area(
            f"Описание {'бага' if kind == 'Баг' else 'задачи'} (произвольный текст, логи, шаги)",
            value=str(current.get("raw_input") or ""),
            height=130,
            key=raw_key,
            placeholder="Вставьте произвольное описание: что делали, какой ответ пришёл, URL, логи… Шаблон соберётся автоматически.",
        )

        if raw_input.strip() and raw_input != st.session_state[last_raw_key]:
            st.session_state[last_raw_key] = raw_input
            derived_title = _derive_issue_title(raw_input, title)
            generated = build_issue_template(kind, scope, derived_title, raw_input)
            if not _clean_issue_title(title) and derived_title:
                st.session_state[f"iss_pending_title_{iid}"] = derived_title
            st.session_state[f"iss_fmt_{iid}"] = generated
            st.rerun()

        ai_label = (
            f"Создать баг (Cursor · {skill_name})"
            if kind == "Баг"
            else f"Создать задачу (Cursor · {skill_name})"
        )
        if st.button(
            ai_label,
            type="primary",
            width="stretch",
            key=f"iss_ai_{iid}",
            icon=":material/smart_toy:",
        ):
            if not raw_input.strip():
                st.error("Вставьте описание задачи или бага перед запуском агента.")
            else:
                derived_title = _derive_issue_title(raw_input, title) or "Новая запись"
                current["kind"] = kind
                current["scope"] = scope
                current["project"] = project
                current["title"] = derived_title
                current["raw_input"] = raw_input
                current["updated_at"] = _now_label()
                try:
                    pass  # агент не записывает данные: сохранение только по кнопке «Сохранить»
                except OSError as exc:
                    st.error(f"Не удалось сохранить описание: {exc}")
                else:
                    prompt = _issue_run_prompt(
                        kind=kind,
                        scope=scope,
                        project=project,
                        title=derived_title,
                        issue_id=iid,
                        raw_input=raw_input,
                    )
                    with st.status(
                        f"Агент Cursor оформляет {'баг' if kind == 'Баг' else 'задачу'} по `{skill_name}`…",
                        expanded=True,
                    ) as status_box:
                        ok, agent_output = _run_cursor_issue_agent(prompt, iid, scope)
                        if ok:
                            status_box.update(label="Агент завершил работу", state="complete")
                        else:
                            status_box.update(label="Не удалось оформить запись", state="error")
                    if not ok:
                        st.error(agent_output or "Не удалось оформить запись.")
                    else:
                        try:
                            new_fmt = _extract_issue_markdown(agent_output, scope)
                            final_title = _resolve_issue_title(title, new_fmt, derived_title)
                            if new_fmt.strip() and final_title:
                                new_fmt = _sync_title_in_markdown(scope, final_title, new_fmt)
                            if final_title:
                                st.session_state[f"iss_pending_title_{iid}"] = final_title
                            st.session_state[f"iss_pending_fmt_{iid}"] = new_fmt
                        except (OSError, json.JSONDecodeError) as exc:
                            st.error(f"Агент завершил работу, но запись не удалось прочитать: {exc}")
                        else:
                            st.session_state.pop(f"iss_fmt_{iid}", None)
                            st.session_state[last_raw_key] = raw_input
                            if new_fmt.strip():
                                st.session_state.iss_agent_flash = (
                                    "hint",
                                    "Чтобы применить изменения, нажмите «Сохранить». Если сохранять не нужно, просто выйди.",
                                )
                            else:
                                st.session_state.iss_agent_flash = (
                                    "warning",
                                    "Агент завершил работу, но готовый текст не найден. Проверьте описание и повторите запуск.",
                                )
                            st.rerun()

        current_fmt_value = str(st.session_state.get(f"iss_fmt_{iid}", current.get("formatted_text") or ""))
        if current_fmt_value.strip() and _clean_issue_title(title):
            synced_fmt = _sync_title_in_markdown(scope, title, current_fmt_value)
            if synced_fmt != current_fmt_value:
                st.session_state[f"iss_fmt_{iid}"] = synced_fmt
                current_fmt_value = synced_fmt

        if current_fmt_value.strip():
            preview_label = "Готовый баг" if kind == "Баг" else "Готовая задача"
            with st.expander(preview_label, expanded=True):
                st.html(ISSUE_PREVIEW_CSS)
                with st.container(border=True, key="iss_preview_box"):
                    st.markdown(current_fmt_value)
            with st.expander("Редактировать исходный текст (.md)", expanded=False):
                formatted_text = st.text_area(
                    "Исходный текст (.md)",
                    value=str(current.get("formatted_text") or ""),
                    height=260,
                    key=f"iss_fmt_{iid}",
                    placeholder=f"Здесь появится оформленный текст по правилам {skill_name}…",
                    label_visibility="collapsed",
                )
        else:
            formatted_text = st.text_area(
                "Готовая задача / баг (.md)",
                value=str(current.get("formatted_text") or ""),
                height=260,
                key=f"iss_fmt_{iid}",
                placeholder=f"Здесь появится оформленный текст по правилам {skill_name}…",
            )

        effective_title = _resolve_issue_title(title, formatted_text)
        validation_errors = _validate_issue_by_rules(kind, scope, effective_title, formatted_text)
        validation_tooltip = (
            ":red[Сохранение и скачивание заблокировано — шаблон не заполнен]"
            if validation_errors
            else None
        )

        clean_name = effective_title
        base_file_name = f"{scope} {_safe_filename(clean_name or 'issue', 'issue')}"
        md_file_name = f"{base_file_name}.md"
        html_file_name = f"{base_file_name}.html"
        html_bytes = (
            _issue_markdown_to_html(f"{scope} {clean_name}".strip(), formatted_text).encode("utf-8")
            if formatted_text.strip()
            else b""
        )

        st.html(ISSUE_PREVIEW_CSS)
        if save_note:
            st.success(save_note)
        b_save, b_dl = st.columns(2)
        with b_save:
            if validation_errors:
                c_save_btn, c_save_hint = st.columns([8, 1], vertical_alignment="center")
                with c_save_btn:
                    st.button(
                        "Сохранить",
                        type="primary",
                        width="stretch",
                        disabled=True,
                        help=validation_tooltip,
                        key=f"iss_save_{iid}",
                    )
                with c_save_hint:
                    st.button(
                        "",
                        icon=":material/warning:",
                        help=validation_tooltip,
                        key=f"iss_val_hint_{iid}",
                    )
            else:
                if st.button(
                    "Сохранить",
                    type="primary",
                    width="stretch",
                    key=f"iss_save_{iid}",
                ):
                    synced_text = _sync_title_in_markdown(scope, clean_name, formatted_text)
                    saved_values = {
                        "kind": kind,
                        "scope": scope,
                        "project": project,
                        "title": clean_name,
                        "raw_input": raw_input,
                        "formatted_text": synced_text,
                    }
                    changed_labels = _issue_changed_labels(_issue_base_values(current), saved_values)
                    saved_label = _now_label()
                    if changed_labels:
                        save_message = f"Сохранено {saved_label}: " + ", ".join(changed_labels) + "."
                    else:
                        save_message = f"Изменений не было, запись уже сохранена ({saved_label})."
                    current["kind"] = kind
                    current["scope"] = scope
                    current["project"] = project
                    current["title"] = clean_name
                    current["raw_input"] = raw_input
                    current["formatted_text"] = synced_text
                    current["updated_at"] = _now_label()
                    if is_draft:
                        issues.insert(0, current)
                    try:
                        save_issues(issues)
                        if is_draft:
                            st.session_state.pop("draft_issue", None)
                            st.session_state.selected_issue_id = current["id"]
                        st.session_state[last_raw_key] = raw_input
                        st.session_state[f"iss_pending_title_{iid}"] = clean_name
                        st.session_state.iss_agent_flash = ("success", save_message)
                        st.rerun()
                    except OSError as exc:
                        st.error(f"Не удалось сохранить: {exc}")
        with b_dl:
            with st.container(key="iss_split_dl"):
                c_dl_md, c_dl_html = st.columns(2, gap=None)
                with c_dl_md:
                    st.download_button(
                        "Скачать .md",
                        data=(formatted_text or "").encode("utf-8"),
                        file_name=md_file_name,
                        mime="text/markdown",
                        width="stretch",
                        disabled=bool(validation_errors),
                        help=validation_tooltip,
                        key=f"iss_dl_md_{iid}",
                    )
                with c_dl_html:
                    st.download_button(
                        "Скачать .html",
                        data=html_bytes,
                        file_name=html_file_name,
                        mime="text/html",
                        width="stretch",
                        disabled=bool(validation_errors),
                        help=validation_tooltip,
                        key=f"iss_dl_html_{iid}",
                    )

        if formatted_text.strip():
            with st.expander("Скопировать готовый текст", expanded=False):
                st.code(formatted_text, language="markdown")

        with st.expander(f"Команда для чата Cursor (оформить по правилам {skill_name})", expanded=False):
            cmd = _issue_cursor_command(
                kind=kind,
                scope=scope,
                project=project,
                title=title or str(current.get("title") or ""),
                issue_id=iid,
            )
            st.code(cmd, language=None)
            st.download_button(
                "Скачать команду (.txt)",
                data=cmd.encode("utf-8"),
                file_name=f"cursor_{skill_name}_command.txt",
                mime="text/plain",
                width="stretch",
                key=f"iss_dl_cmd_{iid}",
            )


def _keep_segmented_selection(widget_key: str, last_key: str, default: str) -> None:
    val = st.session_state.get(widget_key)
    if val is None:
        st.session_state[widget_key] = st.session_state.get(last_key, default)
    else:
        st.session_state[last_key] = val


def _sticky_segmented_control(
    label: str,
    options: list[str],
    *,
    default: str,
    key: str,
    label_visibility: str = "visible",
) -> str:
    last_key = f"{key}__last"
    if last_key not in st.session_state:
        st.session_state[last_key] = default
    if key not in st.session_state or st.session_state[key] is None:
        st.session_state[key] = st.session_state[last_key]
    value = st.segmented_control(
        label,
        options=options,
        key=key,
        label_visibility=label_visibility,
        on_change=_keep_segmented_selection,
        args=(key, last_key, default),
    )
    if value is not None:
        st.session_state[last_key] = value
        return value
    return str(st.session_state[last_key])


def render() -> None:
    _handle_unsaved_decision()
    _handle_checklist_unsaved_decision()
    st.html(ACTION_BUTTONS_CSS)
    selected_tab = _sticky_segmented_control(
        "Рабочая область",
        options=list(TABS),
        default=TABS[0],
        key="qa_active_tab",
        label_visibility="collapsed",
    )

    prev_tab = st.session_state.get("qa_prev_tab", TABS[0])
    st.session_state["qa_prev_tab"] = selected_tab
    if prev_tab == TABS[2] and selected_tab != TABS[2] and st.session_state.get("iss_dirty"):
        st.session_state["iss_nav_target"] = ("tab", selected_tab)
        _unsaved_changes_dialog()
    elif prev_tab == TABS[0] and selected_tab != TABS[0] and st.session_state.get("cl_dirty"):
        st.session_state["cl_nav_target"] = ("tab", selected_tab)
        _checklist_unsaved_dialog()
    elif selected_tab != TABS[2]:
        st.session_state.pop("draft_issue", None)

    if selected_tab == "Чек-листы":
        _render_checklists_tab()
    elif selected_tab == "Коллекция Postman":
        _render_postman_tab()
    else:
        _render_issues_tab()
