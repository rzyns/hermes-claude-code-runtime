from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

REGISTRY_SCHEMA_VERSION = "claude-code-runtime-registry.v1"


@dataclass(frozen=True)
class RuntimePaths:
    hermes_home: Path
    state_dir: Path
    artifacts_dir: Path
    registry_db: Path
    runs_dir: Path


@dataclass(frozen=True)
class RunRecord:
    run_id: str
    created_at: str
    completed_at: str | None
    status: str
    failure_reason: str | None
    origin_profile: str | None
    origin_surface: str
    origin_session_id: str | None
    origin_message_id: str | None
    kanban_task_id: str | None
    workspace: str | None
    claude_session_id: str | None
    claude_code_version: str | None
    model_requested: str
    model_resolved: str | None
    effort: str
    tier: str
    run_dir: Path
    brief_path: Path | None
    result_path: Path | None
    envelope_path: Path | None
    events_path: Path | None
    artifact_paths: tuple[Path, ...]
    total_cost_usd: float | None
    duration_ms: int | None


def paths_for_home(hermes_home: str | Path) -> RuntimePaths:
    """Return profile-scoped Claude Code runtime paths without creating them."""
    home = Path(hermes_home).expanduser()
    state_dir = home / "state" / "claude-code-runtime"
    artifacts_dir = home / "artifacts" / "claude-code-runtime"
    return RuntimePaths(
        hermes_home=home,
        state_dir=state_dir,
        artifacts_dir=artifacts_dir,
        registry_db=state_dir / "registry.sqlite",
        runs_dir=artifacts_dir / "runs",
    )


def initialize_registry(hermes_home: str | Path) -> RuntimePaths:
    """Create the profile-scoped registry and run-artifact directories."""
    paths = assert_registry_paths_confined(hermes_home, include_artifacts=True)
    paths.state_dir.mkdir(parents=True, exist_ok=True)
    paths.runs_dir.mkdir(parents=True, exist_ok=True)
    _assert_registry_paths_confined(paths, include_artifacts=True)
    with sqlite3.connect(paths.registry_db) as db:
        _ensure_schema(db)
    return paths


def assert_registry_paths_confined(hermes_home: str | Path, *, include_artifacts: bool = False) -> RuntimePaths:
    """Return profile paths after checking existing symlinks do not escape the profile.

    This performs no filesystem creation and is safe as an execution preflight.
    """
    paths = paths_for_home(hermes_home)
    _assert_registry_paths_confined(paths, include_artifacts=include_artifacts)
    return paths


def upsert_run_record(hermes_home: str | Path, record: RunRecord) -> RunRecord:
    """Insert or replace one metadata-only run record in the profile registry."""
    paths = assert_registry_paths_confined(hermes_home, include_artifacts=True)
    if not _record_paths_confined(paths, record):
        raise ValueError("record_path_not_confined")
    paths = initialize_registry(hermes_home)
    with sqlite3.connect(paths.registry_db) as db:
        _ensure_schema(db)
        db.execute(
            f"""
            INSERT OR REPLACE INTO runs ({', '.join(_RUN_COLUMNS)})
            VALUES ({', '.join('?' for _ in _RUN_COLUMNS)})
            """,
            _record_to_row(record),
        )
    return record


def list_run_records(hermes_home: str | Path, *, limit: int = 50) -> list[RunRecord]:
    """List recent records without creating profile state when the registry is absent."""
    paths = paths_for_home(hermes_home)
    if not _registry_paths_confined(paths):
        return []
    if not paths.registry_db.exists():
        return []
    safe_limit = max(1, min(int(limit), 500))
    with sqlite3.connect(paths.registry_db) as db:
        db.row_factory = sqlite3.Row
        columns = _existing_run_columns(db)
        if "run_id" not in columns:
            return []
        selected_columns = [name for name in _RUN_COLUMNS if name in columns]
        order_by = "created_at DESC, run_id DESC" if "created_at" in columns else "run_id DESC"
        rows = db.execute(
            f"SELECT {', '.join(selected_columns)} FROM runs ORDER BY {order_by} LIMIT ?",
            (safe_limit,),
        ).fetchall()
    return [_row_to_record(row) for row in rows]


def get_run_record(hermes_home: str | Path, run_id: str) -> RunRecord | None:
    """Return one run record without creating profile state when the registry is absent."""
    paths = paths_for_home(hermes_home)
    if not _registry_paths_confined(paths):
        return None
    if not paths.registry_db.exists():
        return None
    with sqlite3.connect(paths.registry_db) as db:
        db.row_factory = sqlite3.Row
        columns = _existing_run_columns(db)
        if "run_id" not in columns:
            return None
        selected_columns = [name for name in _RUN_COLUMNS if name in columns]
        row = db.execute(
            f"SELECT {', '.join(selected_columns)} FROM runs WHERE run_id = ?",
            (run_id,),
        ).fetchone()
    return _row_to_record(row) if row is not None else None


_RUN_SCHEMA: tuple[tuple[str, str], ...] = (
    ("run_id", "TEXT PRIMARY KEY"),
    ("created_at", "TEXT NOT NULL"),
    ("completed_at", "TEXT"),
    ("status", "TEXT NOT NULL"),
    ("failure_reason", "TEXT"),
    ("origin_profile", "TEXT"),
    ("origin_surface", "TEXT NOT NULL DEFAULT 'unknown'"),
    ("origin_session_id", "TEXT"),
    ("origin_message_id", "TEXT"),
    ("kanban_task_id", "TEXT"),
    ("workspace", "TEXT"),
    ("claude_session_id", "TEXT"),
    ("claude_code_version", "TEXT"),
    ("model_requested", "TEXT NOT NULL DEFAULT ''"),
    ("model_resolved", "TEXT"),
    ("effort", "TEXT NOT NULL DEFAULT ''"),
    ("tier", "TEXT NOT NULL DEFAULT ''"),
    ("run_dir", "TEXT NOT NULL DEFAULT ''"),
    ("brief_path", "TEXT"),
    ("result_path", "TEXT"),
    ("envelope_path", "TEXT"),
    ("events_path", "TEXT"),
    ("artifact_paths_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("total_cost_usd", "REAL"),
    ("duration_ms", "INTEGER"),
)
_RUN_COLUMNS = tuple(name for name, _ddl in _RUN_SCHEMA)


def _assert_registry_paths_confined(paths: RuntimePaths, *, include_artifacts: bool = False) -> None:
    if not _registry_paths_confined(paths, include_artifacts=include_artifacts):
        raise ValueError("registry_path_not_confined")


def _registry_paths_confined(paths: RuntimePaths, *, include_artifacts: bool = False) -> bool:
    if not _directory_path_confined(paths.state_dir.parent, paths.hermes_home):
        return False
    if not _directory_path_confined(paths.state_dir, paths.hermes_home):
        return False
    if not _file_path_confined(paths.registry_db, paths.state_dir):
        return False
    if include_artifacts:
        if not _directory_path_confined(paths.artifacts_dir.parent, paths.hermes_home):
            return False
        if not _directory_path_confined(paths.artifacts_dir, paths.hermes_home):
            return False
        if not _directory_path_confined(paths.runs_dir, paths.hermes_home):
            return False
    return True


def _record_paths_confined(paths: RuntimePaths, record: RunRecord) -> bool:
    if not _directory_path_confined(record.run_dir, paths.runs_dir):
        return False
    for path in _record_pointer_paths(record):
        if path is not None and not _file_path_confined(path, record.run_dir):
            return False
    return True


def _record_pointer_paths(record: RunRecord) -> Iterable[Path | None]:
    yield record.brief_path
    yield record.result_path
    yield record.envelope_path
    yield record.events_path
    yield from record.artifact_paths


def _directory_path_confined(path: Path, root: Path) -> bool:
    root_resolved = root.resolve(strict=False)
    if path.is_symlink():
        return False
    if path.exists():
        return path.is_dir() and path.resolve(strict=False).is_relative_to(root_resolved)
    return path.resolve(strict=False).is_relative_to(root_resolved)


def _file_path_confined(path: Path, root: Path) -> bool:
    root_resolved = root.resolve(strict=False)
    if path.is_symlink():
        return False
    if path.exists():
        return path.is_file() and path.resolve(strict=False).is_relative_to(root_resolved)
    return path.resolve(strict=False).is_relative_to(root_resolved)


def _ensure_schema(db: sqlite3.Connection) -> None:
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS runs (
          run_id TEXT PRIMARY KEY
        )
        """
    )
    existing = {row[1] for row in db.execute("PRAGMA table_info(runs)").fetchall()}
    for name, ddl in _RUN_SCHEMA:
        if name in existing:
            continue
        db.execute(f"ALTER TABLE runs ADD COLUMN {name} {ddl}")
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS metadata (
          key TEXT PRIMARY KEY,
          value TEXT NOT NULL
        )
        """
    )
    db.execute(
        "INSERT OR REPLACE INTO metadata(key, value) VALUES (?, ?)",
        ("schema_version", REGISTRY_SCHEMA_VERSION),
    )


def _existing_run_columns(db: sqlite3.Connection) -> set[str]:
    return {str(row[1]) for row in db.execute("PRAGMA table_info(runs)").fetchall()}


def _record_to_row(record: RunRecord) -> tuple[Any, ...]:
    values: dict[str, Any] = {
        "run_id": record.run_id,
        "created_at": record.created_at,
        "completed_at": record.completed_at,
        "status": record.status,
        "failure_reason": record.failure_reason,
        "origin_profile": record.origin_profile,
        "origin_surface": record.origin_surface,
        "origin_session_id": record.origin_session_id,
        "origin_message_id": record.origin_message_id,
        "kanban_task_id": record.kanban_task_id,
        "workspace": record.workspace,
        "claude_session_id": record.claude_session_id,
        "claude_code_version": record.claude_code_version,
        "model_requested": record.model_requested,
        "model_resolved": record.model_resolved,
        "effort": record.effort,
        "tier": record.tier,
        "run_dir": str(record.run_dir),
        "brief_path": _optional_path(record.brief_path),
        "result_path": _optional_path(record.result_path),
        "envelope_path": _optional_path(record.envelope_path),
        "events_path": _optional_path(record.events_path),
        "artifact_paths_json": json.dumps([str(path) for path in record.artifact_paths], ensure_ascii=False),
        "total_cost_usd": record.total_cost_usd,
        "duration_ms": record.duration_ms,
    }
    return tuple(values[name] for name in _RUN_COLUMNS)


def _row_to_record(row: sqlite3.Row) -> RunRecord:
    return RunRecord(
        run_id=str(_row_get(row, "run_id", "")),
        created_at=str(_row_get(row, "created_at", "")),
        completed_at=_optional_str(_row_get(row, "completed_at")),
        status=str(_row_get(row, "status", "")),
        failure_reason=_optional_str(_row_get(row, "failure_reason")),
        origin_profile=_optional_str(_row_get(row, "origin_profile")),
        origin_surface=str(_row_get(row, "origin_surface", "unknown")),
        origin_session_id=_optional_str(_row_get(row, "origin_session_id")),
        origin_message_id=_optional_str(_row_get(row, "origin_message_id")),
        kanban_task_id=_optional_str(_row_get(row, "kanban_task_id")),
        workspace=_optional_str(_row_get(row, "workspace")),
        claude_session_id=_optional_str(_row_get(row, "claude_session_id")),
        claude_code_version=_optional_str(_row_get(row, "claude_code_version")),
        model_requested=str(_row_get(row, "model_requested", "")),
        model_resolved=_optional_str(_row_get(row, "model_resolved")),
        effort=str(_row_get(row, "effort", "")),
        tier=str(_row_get(row, "tier", "")),
        run_dir=Path(str(_row_get(row, "run_dir", ""))),
        brief_path=_optional_path_from_db(_row_get(row, "brief_path")),
        result_path=_optional_path_from_db(_row_get(row, "result_path")),
        envelope_path=_optional_path_from_db(_row_get(row, "envelope_path")),
        events_path=_optional_path_from_db(_row_get(row, "events_path")),
        artifact_paths=tuple(Path(value) for value in _json_list(_row_get(row, "artifact_paths_json", "[]"))),
        total_cost_usd=_optional_float(_row_get(row, "total_cost_usd")),
        duration_ms=_optional_int(_row_get(row, "duration_ms")),
    )


def _row_get(row: sqlite3.Row, key: str, default: Any = None) -> Any:
    return row[key] if key in row.keys() else default


def _optional_path(path: Path | None) -> str | None:
    return str(path) if path is not None else None


def _optional_path_from_db(value: Any) -> Path | None:
    text = _optional_str(value)
    return Path(text) if text else None


def _optional_str(value: Any) -> str | None:
    return str(value) if value is not None else None


def _optional_float(value: Any) -> float | None:
    return float(value) if value is not None else None


def _optional_int(value: Any) -> int | None:
    return int(value) if value is not None else None


def _json_list(value: Any) -> list[str]:
    if value is None:
        return []
    loaded = json.loads(str(value))
    if not isinstance(loaded, list) or not all(isinstance(item, str) for item in loaded):
        raise ValueError("artifact_paths_json must contain a list of strings")
    return loaded
