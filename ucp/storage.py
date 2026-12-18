"""Чтение и запись JSON-данных UCP в каталоге data/."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

DATA_DIR = Path(__file__).resolve().parent / "data"
COLLECTIONS_FILE = DATA_DIR / "collections.json"
CHECKLISTS_FILE = DATA_DIR / "checklists.json"
ISSUES_FILE = DATA_DIR / "issues.json"
TEST_RUNS_FILE = DATA_DIR / "test_runs.json"
DB_PROFILES_FILE = DATA_DIR / "db_profiles.json"
SQL_SNIPPETS_FILE = DATA_DIR / "sql_snippets.json"

DEFAULT_COLLECTIONS: dict[str, Any] = {"collections": []}
DEFAULT_CHECKLISTS: dict[str, Any] = {"checklists": []}
DEFAULT_ISSUES: dict[str, Any] = {"issues": []}
DEFAULT_TEST_RUNS: dict[str, Any] = {"runs": []}
DEFAULT_DB_PROFILES: dict[str, Any] = {"profiles": []}
DEFAULT_SQL_SNIPPETS: dict[str, Any] = {"snippets": []}


def ensure_data_dir() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)


def _read_json(path: Path, default: dict[str, Any]) -> dict[str, Any]:
    ensure_data_dir()
    if not path.exists():
        path.write_text(
            json.dumps(default, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return dict(default)
    text = path.read_text(encoding="utf-8")
    if not text.strip():
        return dict(default)
    data = json.loads(text)
    if not isinstance(data, dict):
        return dict(default)
    return data


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    ensure_data_dir()
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def load_collections() -> list[dict[str, Any]]:
    data = _read_json(COLLECTIONS_FILE, DEFAULT_COLLECTIONS)
    collections = data.get("collections", [])
    if not isinstance(collections, list):
        collections = []
    return collections


def save_collections(collections: list[dict[str, Any]]) -> None:
    _write_json(COLLECTIONS_FILE, {"collections": collections})


def load_checklists() -> list[dict[str, Any]]:
    data = _read_json(CHECKLISTS_FILE, DEFAULT_CHECKLISTS)
    checklists = data.get("checklists", [])
    if not isinstance(checklists, list):
        checklists = []
    return checklists


def save_checklists(checklists: list[dict[str, Any]]) -> None:
    _write_json(CHECKLISTS_FILE, {"checklists": checklists})


def load_issues() -> list[dict[str, Any]]:
    data = _read_json(ISSUES_FILE, DEFAULT_ISSUES)
    issues = data.get("issues", [])
    if not isinstance(issues, list):
        issues = []
    return issues


def save_issues(issues: list[dict[str, Any]]) -> None:
    _write_json(ISSUES_FILE, {"issues": issues})


def load_test_runs() -> list[dict[str, Any]]:
    data = _read_json(TEST_RUNS_FILE, DEFAULT_TEST_RUNS)
    runs = data.get("runs", [])
    if not isinstance(runs, list):
        runs = []
    return runs


def save_test_runs(runs: list[dict[str, Any]]) -> None:
    _write_json(TEST_RUNS_FILE, {"runs": runs})


def append_test_run(
    *,
    run_date: str,
    status: str,
    passed_count: int,
    failed_count: int,
    duration_sec: float,
) -> None:
    runs = load_test_runs()
    runs.insert(
        0,
        {
            "run_date": run_date,
            "status": status,
            "passed_count": passed_count,
            "failed_count": failed_count,
            "duration_sec": duration_sec,
        },
    )
    save_test_runs(runs)


def new_collection_id() -> str:
    return str(uuid.uuid4())


def new_check_id() -> str:
    return str(uuid.uuid4())


def new_profile_id() -> str:
    return str(uuid.uuid4())


def new_snippet_id() -> str:
    return str(uuid.uuid4())


def new_checklist_id() -> str:
    return str(uuid.uuid4())


def new_issue_id() -> str:
    return str(uuid.uuid4())


def load_db_profiles() -> list[dict[str, Any]]:
    data = _read_json(DB_PROFILES_FILE, DEFAULT_DB_PROFILES)
    profiles = data.get("profiles", [])
    if not isinstance(profiles, list):
        profiles = []
    return profiles


def save_db_profiles(profiles: list[dict[str, Any]]) -> None:
    _write_json(DB_PROFILES_FILE, {"profiles": profiles})


def load_sql_snippets() -> list[dict[str, Any]]:
    data = _read_json(SQL_SNIPPETS_FILE, DEFAULT_SQL_SNIPPETS)
    snippets = data.get("snippets", [])
    if not isinstance(snippets, list):
        snippets = []
    return snippets


def save_sql_snippets(snippets: list[dict[str, Any]]) -> None:
    _write_json(SQL_SNIPPETS_FILE, {"snippets": snippets})