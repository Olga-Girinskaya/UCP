"""Чек-листы, коллекции Postman и оформление задач/багов."""

from __future__ import annotations

import copy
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
- skill `qa-postman`
- skill `postman-collection-tests`
Если указания skill расходятся, для скриптов Tests ориентируйся на `postman-collection-tests`.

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
- skill `qa-bugs`

Контекст:
- Файл данных: `ucp/data/issues.json`
- Запись: «{title}» (id: `{issue_id}`, тип: {kind}, область: {scope}, проект: {project})
- Сырое описание от QA лежит в поле `raw_input` этой записи.

Требования:
1. Заголовок и имя файла начинаются строго с `{scope}` без слов «Баг» или «Задача».
2. Соблюдай строгий порядок секций из skill `qa-bugs`. Не добавляй секции «Подсказки для реализации» и «Тест-идеи».
3. Для бага не предлагай причину ошибки и способ её исправления.
4. Запиши готовый Markdown в поле `formatted_text` записи в `ucp/data/issues.json` и при необходимости сохрани файл в `docs/`."""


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


def _extract_checklist_markdown(output: str) -> str:
    text = (output or "").replace("\r\n", "\n").strip()
    if not text:
        return ""
    fenced = re.search(r"```(?:markdown|md)?\s*\n(\|.*?)```", text, flags=re.IGNORECASE | re.DOTALL)
    if fenced:
        text = fenced.group(1).strip()
    match = re.search(r"^\|\s*ID\s*\|", text, flags=re.IGNORECASE | re.MULTILINE)
    if not match:
        return ""
    table: list[str] = []
    for line in text[match.start():].splitlines():
        stripped = line.strip().strip("`")
        if stripped.startswith("|"):
            table.append(stripped)
            continue
        if table and not stripped:
            continue
        if table:
            break
    if len(table) < 3:
        return ""
    return "\n".join(table)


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


def _apply_checklist_fields(
    current: dict[str, Any],
    *,
    title: str,
    project: str,
    mode: str,
    task_input: str,
    content: str,
) -> None:
    current["title"] = title.strip() or "Без названия"
    current["project"] = project
    current["mode"] = mode
    current["task_input"] = task_input
    current["content"] = content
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


def _reload_checklist_content(checklist_id: str) -> str:
    refreshed = load_checklists()
    item = _find_by_id(refreshed, checklist_id)
    if not item:
        return ""
    return str(item.get("content") or "")


_AUTO_ISSUE_TITLE = re.compile(r"\s*\(\d{2}\.\d{2}\.\d{4}\s+\d{2}:\d{2}\)\s*$")
_AUTO_CHECKLIST_TITLE = re.compile(r"^Новый чек-лист \(\d{2}\.\d{2}\.\d{4} \d{2}:\d{2}\)$")

CHECKLIST_LIST_CSS = """
<style>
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


def build_issue_template(kind: str, scope: str, title: str, raw_input: str) -> str:
    clean_title = re.sub(r"^\s*\[(Back|Front)\]\s*", "", title.strip(), flags=re.IGNORECASE)
    clean_title = re.sub(r"^(Баг|Задача)\s*[:\-–—]?\s*", "", clean_title, flags=re.IGNORECASE).strip()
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
        "## Проблема\n<какую проблему решаем>\n\n"
        "## Цель\n<чего нужно достичь>\n\n"
        "## Ожидаемое поведение\n"
        "1. <поведение 1>\n"
        "2. <поведение 2>\n\n"
        "## Критерии приёмки\n"
        "- <критерий 1>\n"
        "- <критерий 2>\n"
    )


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

    col_list, col_editor = st.columns([1, 2], gap="large")

    with col_list:
        st.markdown("**Сохранённые чек-листы**")
        if st.button("+ Новый чек-лист", width="stretch", type="primary"):
            new_item = {
                "id": new_checklist_id(),
                "title": "Новый чек-лист",
                "project": "UCP",
                "mode": "Создать по задаче (Cursor)",
                "task_input": "",
                "content": "",
                "updated_at": _now_label(),
            }
            checklists.insert(0, new_item)
            try:
                save_checklists(checklists)
                st.session_state.selected_checklist_id = new_item["id"]
                st.rerun()
            except OSError as exc:
                st.error(f"Не удалось сохранить: {exc}")

        if not checklists:
            st.info("Чек-листов пока нет. Нажмите «+ Новый чек-лист».")
        else:
            ids = [c["id"] for c in checklists if c.get("id")]
            if st.session_state.selected_checklist_id not in ids:
                st.session_state.selected_checklist_id = ids[0]

            st.html(CHECKLIST_LIST_CSS)
            selected_for_delete: list[str] = []
            for item in checklists:
                item_id = item.get("id")
                if not item_id:
                    continue
                is_active = item_id == st.session_state.selected_checklist_id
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
                        st.session_state.selected_checklist_id = item_id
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
        current = _find_by_id(checklists, st.session_state.selected_checklist_id)
        if not current:
            st.info("Выберите чек-лист слева или создайте новый.")
            return

        cid = current["id"]
        mode = st.segmented_control(
            "Способ создания",
            options=["Создать по задаче (Cursor)", "Вставить свой без формата"],
            default=current.get("mode") if current.get("mode") in ("Создать по задаче (Cursor)", "Вставить свой без формата") else "Создать по задаче (Cursor)",
            key=f"cl_mode_{cid}",
        ) or "Создать по задаче (Cursor)"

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
        agent_log = str(st.session_state.get(f"cl_agent_log_{cid}") or "").strip()
        if agent_log:
            with st.expander("Ответ агента Cursor", expanded=False):
                st.code(agent_log[-6000:], language=None)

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
                    try:
                        save_checklists(checklists)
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
                            if agent_output:
                                st.code(agent_output[-4000:], language=None)
                            if ok:
                                status_box.update(label="Агент завершил работу", state="complete")
                            else:
                                status_box.update(label="Не удалось создать чек-лист", state="error")
                        st.session_state[f"cl_agent_log_{cid}"] = agent_output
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
                                st.session_state.pop(f"cl_content_{cid}", None)
                                if new_content.strip():
                                    st.session_state.cl_agent_flash = (
                                        "success",
                                        "Чек-лист создан и записан в поле ниже.",
                                    )
                                else:
                                    st.session_state.cl_agent_flash = (
                                        "warning",
                                        "Агент завершил работу, но таблица чек-листа не найдена. Откройте «Ответ агента Cursor» и повторите запуск.",
                                    )
                                st.rerun()

        stored_content = str(current.get("content") or "")
        if stored_content.strip():
            _, preview_table = _checklist_table(stored_content)
            preview_label = (
                f"Готовый чек-лист ({len(preview_table)} проверок)"
                if preview_table is not None
                else "Готовый чек-лист"
            )
            with st.expander(preview_label, expanded=False):
                _render_checklist_preview(title, stored_content)
            with st.expander("Исходный текст чек-листа", expanded=False):
                content = st.text_area(
                    "Готовый чек-лист (произвольный текст или Markdown)",
                    value=stored_content,
                    height=220,
                    key=f"cl_content_{cid}",
                    placeholder="Вставьте готовый чек-лист без жёсткого формата — или создайте его кнопкой выше…",
                )
        else:
            content = st.text_area(
                "Готовый чек-лист (произвольный текст или Markdown)",
                value=stored_content,
                height=220,
                key=f"cl_content_{cid}",
                placeholder="Вставьте готовый чек-лист без жёсткого формата — или создайте его кнопкой выше…",
            )

        b_save, b_dl, b_go = st.columns(3)
        with b_save:
            if st.button("Сохранить чек-лист", width="stretch", key=f"cl_save_{cid}"):
                _apply_checklist_fields(
                    current,
                    title=title,
                    project=project,
                    mode=mode,
                    task_input=task_input,
                    content=content,
                )
                try:
                    save_checklists(checklists)
                    st.success("Чек-лист сохранён.")
                except OSError as exc:
                    st.error(f"Не удалось сохранить: {exc}")

        with b_dl:
            has_content = bool(content.strip())
            md_bytes = (
                _checklist_markdown_export(title, content).encode("utf-8")
                if has_content
                else b""
            )
            st.download_button(
                "Скачать .md",
                data=md_bytes,
                file_name=_checklist_md_filename(title),
                mime="text/markdown",
                icon=":material/download:",
                width="stretch",
                disabled=not has_content,
                key=f"cl_dl_md_{cid}",
            )

        with b_go:
            st.button(
                "Использовать в Postman →",
                width="stretch",
                key=f"cl_go_{cid}",
                on_click=_open_checklist_in_postman,
                args=(cid,),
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

    # Шаг 1. Коллекция Postman
    with st.container(border=True):
        st.markdown("**1. Коллекция Postman**")
        col_mode = st.segmented_control(
            "Режим коллекции",
            options=["Выбрать / Импорт JSON", "Создать новую"],
            default="Выбрать / Импорт JSON",
            key="postman_col_mode",
            label_visibility="collapsed",
        ) or "Выбрать / Импорт JSON"

        if col_mode == "Создать новую":
            c_name, c_btn = st.columns([3, 1], vertical_alignment="bottom")
            with c_name:
                new_name = st.text_input("Название новой коллекции", placeholder="Например: UCP Auth API")
            with c_btn:
                if st.button("Создать", type="primary", width="stretch"):
                    name = new_name.strip()
                    if not name:
                        st.error("Введите название коллекции.")
                    else:
                        new_item = {"id": new_collection_id(), "name": name, "checks": []}
                        collections.insert(0, new_item)
                        try:
                            save_collections(collections)
                            st.session_state.selected_collection_id = new_item["id"]
                            st.success(f"Коллекция «{name}» создана.")
                            st.rerun()
                        except OSError as exc:
                            st.error(f"Не удалось сохранить: {exc}")
        else:
            labels = {c["id"]: c.get("name", "Без названия") for c in collections if c.get("id")}
            if labels:
                options = list(labels.keys())
                if st.session_state.selected_collection_id not in options:
                    st.session_state.selected_collection_id = options[0]
                chosen_id = st.selectbox(
                    "Текущая коллекция",
                    options=options,
                    index=options.index(st.session_state.selected_collection_id),
                    format_func=lambda cid: labels[cid],
                )
                st.session_state.selected_collection_id = chosen_id
            else:
                st.info("Коллекций пока нет. Загрузите JSON ниже или создайте новую.")
                st.session_state.selected_collection_id = None

            with st.expander("Импорт готовой коллекции Postman (.json)", expanded=not collections):
                uploaded = st.file_uploader("JSON коллекции Postman v2.1", type=["json"], key="postman_import_file")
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
                                        st.success(f"Коллекция заменена: «{imp_name}» ({len(imp_checks)} запросов).")
                                        st.rerun()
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
                                    st.success(f"Импортирована «{imp_name}» ({len(imp_checks)} запросов).")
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
        source_mode = st.segmented_control(
            "Источник чек-листа",
            options=["Из сохранённых", "Вставить свой без формата"],
            default="Из сохранённых" if checklists else "Вставить свой без формата",
            key=f"pm_src_{collection['id']}",
            label_visibility="collapsed",
        ) or "Вставить свой без формата"

        checklist_source_desc = "поле `checklist_draft` этой коллекции в `ucp/data/collections.json`"
        selected_cl_id: str | None = None

        if source_mode == "Из сохранённых":
            if not checklists:
                st.info("Сохранённых чек-листов пока нет. Создайте на вкладке «Чек-листы» или вставьте текст без формата.")
            else:
                cl_ids = [c["id"] for c in checklists if c.get("id")]
                cl_labels = {
                    c["id"]: f"[{c.get('project', 'UCP')}] {c.get('title', 'Без названия')}"
                    for c in checklists
                    if c.get("id")
                }
                default_cl = st.session_state.get("postman_checklist_id")
                idx = cl_ids.index(default_cl) if default_cl in cl_ids else 0
                selected_cl_id = st.selectbox(
                    "Выберите сохранённый чек-лист",
                    options=cl_ids,
                    index=idx,
                    format_func=lambda cid: cl_labels[cid],
                )
                st.session_state.postman_checklist_id = selected_cl_id
                chosen_cl = _find_by_id(checklists, selected_cl_id)
                if chosen_cl:
                    checklist_source_desc = (
                        f"чек-лист «{chosen_cl.get('title', 'Без названия')}» "
                        f"(id: `{selected_cl_id}`) в `ucp/data/checklists.json`"
                    )
                    preview_text = str(chosen_cl.get("content") or chosen_cl.get("task_input") or "").strip()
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

    # Шаг 3. Команда Cursor и запросы коллекции
    with st.container(border=True):
        st.markdown("**3. Команда для чата Cursor и экспорт**")
        edits_block = edits_text.strip() or "<допиши сюда, что изменить или добавить; если блок пустой — обнови коллекцию по чек-листу>"
        cursor_cmd = POSTMAN_CURSOR_TEMPLATE.format(
            collection_name=collection_name,
            collection_id=collection["id"],
            checklist_source=checklist_source_desc,
            safe_export_name=_safe_filename(collection_name, "collection"),
            edits_block=edits_block,
        )
        st.code(cursor_cmd, language=None)

        c_dl_cmd, c_dl_json = st.columns(2)
        with c_dl_cmd:
            st.download_button(
                "Скачать команду (.txt)",
                data=cursor_cmd.encode("utf-8"),
                file_name="ucp_cursor_postman_command.txt",
                mime="text/plain",
                width="stretch",
            )
        with c_dl_json:
            try:
                export_payload = export_postman_payload(collection, checks)
                export_bytes = json.dumps(export_payload, ensure_ascii=False, indent=2).encode("utf-8")
                st.download_button(
                    "Скачать Postman Collection v2.1 (.json)",
                    data=export_bytes,
                    file_name=f"{_safe_filename(collection_name, 'collection')}_postman.json",
                    mime="application/json",
                    type="primary",
                    width="stretch",
                )
            except (json.JSONDecodeError, ValueError) as exc:
                st.error(f"Ошибка экспорта: {exc}")

        st.markdown(f"**Запросы в коллекции ({len(checks)})**")
        if not checks:
            st.caption("Запросов пока нет. Импортируйте JSON или запустите команду в Cursor.")
        else:
            for idx, check in enumerate(checks):
                check_id = str(check.get("id") or idx)
                folder = str(check.get("folder") or "").strip()
                prefix = f"{folder} / " if folder else ""
                method = str(check.get("method") or "GET").upper()
                label = f"**{method}** · {prefix}{check.get('title', 'Без названия')}"

                r1, r2 = st.columns([6, 1], vertical_alignment="center")
                with r1:
                    checked = st.checkbox(label, value=bool(check.get("is_checked")), key=f"pm_chk_{check_id}")
                    if checked != bool(check.get("is_checked")):
                        check["is_checked"] = checked
                        try:
                            save_collections(collections)
                        except OSError as exc:
                            st.error(f"Не удалось сохранить: {exc}")
                with r2:
                    if st.button("Удалить", key=f"pm_del_{check_id}", width="stretch"):
                        remove_check_from_postman(collection, check_id)
                        checks.pop(idx)
                        try:
                            save_collections(collections)
                            st.rerun()
                        except OSError as exc:
                            st.error(f"Не удалось сохранить: {exc}")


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

    with col_list:
        st.markdown("**Сохранённые задачи и баги**")
        if st.button("+ Новая задача / баг", width="stretch", type="primary"):
            new_item = {
                "id": new_issue_id(),
                "kind": "Баг",
                "scope": "[Back]",
                "project": "UCP",
                "title": "Новая запись",
                "raw_input": "",
                "formatted_text": "",
                "updated_at": _now_label(),
            }
            issues.insert(0, new_item)
            try:
                save_issues(issues)
                st.session_state.selected_issue_id = new_item["id"]
                st.rerun()
            except OSError as exc:
                st.error(f"Не удалось сохранить: {exc}")

        if not issues:
            st.info("Записей пока нет. Нажмите «+ Новая задача / баг».")
        else:
            ids = [i["id"] for i in issues if i.get("id")]
            if st.session_state.selected_issue_id not in ids:
                st.session_state.selected_issue_id = ids[0]

            selected_for_delete: list[str] = []
            for item in issues:
                item_id = item.get("id")
                if not item_id:
                    continue
                is_active = item_id == st.session_state.selected_issue_id
                is_bug = str(item.get("kind") or "Баг") == "Баг"
                kind_mark = ":red[:material/bug_report:]" if is_bug else ":green[:material/task_alt:]"
                kind_name = "баг" if is_bug else "задача"
                label = f"{item.get('scope', '[Back]')} {item.get('title', 'Без названия')}"
                updated_at = str(item.get("updated_at") or "").strip()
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
                        width="stretch",
                    ):
                        st.session_state.selected_issue_id = item_id
                        st.rerun()
                    if updated_at:
                        st.caption(updated_at)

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
        current = _find_by_id(issues, st.session_state.selected_issue_id)
        if not current:
            st.info("Выберите запись слева или создайте новую.")
            return

        iid = current["id"]
        saved_at = str(current.get("updated_at") or "").strip()
        if saved_at:
            st.caption(f"Сохранено: {saved_at}")
        c1, c2, c3 = st.columns(3)
        with c1:
            kind = st.segmented_control(
                "Тип",
                options=["Баг", "Задача"],
                default=current.get("kind") if current.get("kind") in ("Баг", "Задача") else "Баг",
                key=f"iss_kind_{iid}",
            ) or "Баг"
        with c2:
            scope = st.segmented_control(
                "Область",
                options=["[Back]", "[Front]"],
                default=current.get("scope") if current.get("scope") in ("[Back]", "[Front]") else "[Back]",
                key=f"iss_scope_{iid}",
            ) or "[Back]"
        with c3:
            proj_idx = PROJECTS.index(current["project"]) if current.get("project") in PROJECTS else 0
            project = st.selectbox("Проект", PROJECTS, index=proj_idx, key=f"iss_proj_{iid}")

        title = st.text_input(
            "Суть (без слов «Баг» и «Задача»)",
            value=str(current.get("title") or ""),
            key=f"iss_title_{iid}",
            placeholder="Например: 500 ошибка при передаче пустого параметра limit в GET /orders",
        )

        raw_input = st.text_area(
            "Произвольное описание (логи, шаги, заметки)",
            value=str(current.get("raw_input") or ""),
            height=130,
            key=f"iss_raw_{iid}",
            placeholder="Напишите всё, что есть: что делали, какой ответ пришёл, URL, логи…",
        )

        if st.button("Собрать шаблон по правилам qa-bugs", width="content", key=f"iss_tpl_{iid}"):
            generated = build_issue_template(kind, scope, title, raw_input)
            current["formatted_text"] = generated
            current["kind"] = kind
            current["scope"] = scope
            current["project"] = project
            current["title"] = title.strip() or "Без названия"
            current["raw_input"] = raw_input
            current["updated_at"] = _now_label()
            try:
                save_issues(issues)
                st.session_state[f"iss_fmt_{iid}"] = generated
                st.rerun()
            except OSError as exc:
                st.error(f"Не удалось сохранить: {exc}")

        formatted_text = st.text_area(
            "Готовая задача / баг (можно редактировать)",
            value=str(current.get("formatted_text") or ""),
            height=260,
            key=f"iss_fmt_{iid}",
            placeholder="Здесь появится оформленный текст по шаблону qa-bugs…",
        )

        clean_name = re.sub(r"^\s*\[(Back|Front)\]\s*", "", title.strip(), flags=re.IGNORECASE)
        file_name = f"{scope} {_safe_filename(clean_name or 'issue', 'issue')}.md"

        b_save, b_dl = st.columns(2)
        with b_save:
            if st.button("Сохранить", type="primary", width="stretch", key=f"iss_save_{iid}"):
                current["kind"] = kind
                current["scope"] = scope
                current["project"] = project
                current["title"] = title.strip() or "Без названия"
                current["raw_input"] = raw_input
                current["formatted_text"] = formatted_text
                current["updated_at"] = _now_label()
                try:
                    save_issues(issues)
                    st.success("Запись сохранена.")
                except OSError as exc:
                    st.error(f"Не удалось сохранить: {exc}")
        with b_dl:
            st.download_button(
                "Скачать (.md)",
                data=(formatted_text or "").encode("utf-8"),
                file_name=file_name,
                mime="text/markdown",
                width="stretch",
                disabled=not formatted_text.strip(),
                key=f"iss_dl_{iid}",
            )

        if formatted_text.strip():
            with st.expander("Скопировать готовый текст", expanded=False):
                st.code(formatted_text, language="markdown")

        with st.expander("Команда для чата Cursor (оформить по правилам qa-bugs)", expanded=False):
            cmd = ISSUE_CURSOR_TEMPLATE.format(
                kind_accusative="баг-репорт" if kind == "Баг" else "задачу",
                title=title.strip() or current.get("title") or "Без названия",
                issue_id=iid,
                kind=kind,
                scope=scope,
                project=project,
            )
            st.code(cmd, language=None)
            st.download_button(
                "Скачать команду (.txt)",
                data=cmd.encode("utf-8"),
                file_name="cursor_issue_command.txt",
                mime="text/plain",
                width="stretch",
                key=f"iss_dl_cmd_{iid}",
            )


def _open_checklist_in_postman(checklist_id: str) -> None:
    """Переключает вкладку до создания виджета: писать key после segmented_control нельзя."""
    st.session_state.postman_checklist_id = checklist_id
    st.session_state.qa_active_tab = TABS[1]


def render() -> None:
    if "qa_active_tab" not in st.session_state:
        st.session_state.qa_active_tab = TABS[0]

    selected_tab = st.segmented_control(
        "Рабочая область",
        options=list(TABS),
        key="qa_active_tab",
        label_visibility="collapsed",
    ) or TABS[0]

    if selected_tab == "Чек-листы":
        _render_checklists_tab()
    elif selected_tab == "Коллекция Postman":
        _render_postman_tab()
    else:
        _render_issues_tab()
