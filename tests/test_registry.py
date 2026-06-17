from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import sqlite3
import sys

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN_ROOT))

from claude_code_runtime.registry import RuntimePaths, RunRecord, get_run_record, list_run_records, paths_for_home, upsert_run_record


def _sample_record(hermes_home: Path, run_id: str = "run-1") -> RunRecord:
    run_dir = hermes_home / "artifacts" / "claude-code-runtime" / "runs" / run_id
    return RunRecord(
        run_id=run_id,
        created_at="2026-06-14T00:00:00Z",
        completed_at="2026-06-14T00:00:05Z",
        status="succeeded",
        failure_reason=None,
        origin_profile="default",
        origin_surface="cli",
        origin_session_id="webui-session",
        origin_message_id=None,
        kanban_task_id=None,
        workspace="/workspace/project",
        claude_session_id="claude-session",
        claude_code_version="2.1.170 (Claude Code)",
        model_requested="opus",
        model_resolved="claude-opus-4-8",
        effort="high",
        tier="T1",
        run_dir=run_dir,
        brief_path=run_dir / "brief.md",
        result_path=run_dir / "result.md",
        envelope_path=run_dir / "envelope.json",
        events_path=run_dir / "events.ndjson",
        artifact_paths=(run_dir / "artifacts" / "finding.md",),
        total_cost_usd=0.03,
        duration_ms=5000,
    )


def test_paths_for_home_are_profile_scoped_without_creating_files(tmp_path: Path) -> None:
    hermes_home = tmp_path / "profile-home"

    paths = paths_for_home(hermes_home)

    assert paths == RuntimePaths(
        hermes_home=hermes_home,
        state_dir=hermes_home / "state" / "claude-code-runtime",
        artifacts_dir=hermes_home / "artifacts" / "claude-code-runtime",
        registry_db=hermes_home / "state" / "claude-code-runtime" / "registry.sqlite",
        runs_dir=hermes_home / "artifacts" / "claude-code-runtime" / "runs",
    )
    assert not hermes_home.exists()


def test_initialize_registry_creates_only_profile_scoped_state(tmp_path: Path) -> None:
    from claude_code_runtime.registry import initialize_registry

    hermes_home = tmp_path / "profile-home"
    outside = tmp_path / "outside"
    outside.mkdir()

    paths = initialize_registry(hermes_home)

    assert paths.registry_db.is_file()
    assert paths.runs_dir.is_dir()
    assert not (outside / "registry.sqlite").exists()
    assert paths.registry_db.is_relative_to(hermes_home)
    assert paths.runs_dir.is_relative_to(hermes_home)


def test_registry_insert_list_show_metadata_without_raw_prompt_or_tokens(tmp_path: Path) -> None:
    hermes_home = tmp_path / "profile-home"
    assert list_run_records(hermes_home) == []
    assert get_run_record(hermes_home, "missing") is None
    assert not hermes_home.exists()

    run_dir = hermes_home / "artifacts" / "claude-code-runtime" / "runs" / "run-1"
    record = RunRecord(
        run_id="run-1",
        created_at="2026-06-14T00:00:00Z",
        completed_at="2026-06-14T00:00:05Z",
        status="succeeded",
        failure_reason=None,
        origin_profile="default",
        origin_surface="cli",
        origin_session_id="webui-session",
        origin_message_id=None,
        kanban_task_id=None,
        workspace="/workspace/project",
        claude_session_id="claude-session",
        claude_code_version="2.1.170 (Claude Code)",
        model_requested="opus",
        model_resolved="claude-opus-4-8",
        effort="high",
        tier="T1",
        run_dir=run_dir,
        brief_path=run_dir / "brief.md",
        result_path=run_dir / "result.md",
        envelope_path=run_dir / "envelope.json",
        events_path=run_dir / "events.ndjson",
        artifact_paths=(run_dir / "artifacts" / "finding.md",),
        total_cost_usd=0.03,
        duration_ms=5000,
    )

    upsert_run_record(hermes_home, record)

    listed = list_run_records(hermes_home)
    assert listed == [record]
    assert get_run_record(hermes_home, "run-1") == record

    with __import__("sqlite3").connect(paths_for_home(hermes_home).registry_db) as db:
        rows = db.execute("SELECT * FROM runs").fetchall()
        serialized_rows = repr(rows)
    assert "sensitive prompt body" not in serialized_rows
    assert "HERMES_RUN_TOKEN" not in serialized_rows
    assert "super-secret-token-value" not in serialized_rows


def test_registry_list_show_do_not_migrate_existing_legacy_db(tmp_path: Path) -> None:
    hermes_home = tmp_path / "profile-home"
    paths = paths_for_home(hermes_home)
    paths.state_dir.mkdir(parents=True)
    with sqlite3.connect(paths.registry_db) as db:
        db.execute(
            """
            CREATE TABLE runs (
              run_id TEXT PRIMARY KEY,
              created_at TEXT NOT NULL,
              status TEXT NOT NULL,
              tier TEXT NOT NULL,
              model_requested TEXT NOT NULL,
              run_dir TEXT NOT NULL
            )
            """
        )
        db.execute(
            """
            INSERT INTO runs(run_id, created_at, status, tier, model_requested, run_dir)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                "legacy-run",
                "2026-06-14T00:00:00Z",
                "succeeded",
                "T1",
                "opus",
                str(paths.runs_dir / "legacy-run"),
            ),
        )
    with sqlite3.connect(paths.registry_db) as db:
        before_columns = db.execute("PRAGMA table_info(runs)").fetchall()
        before_tables = db.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name").fetchall()

    listed = list_run_records(hermes_home)
    shown = get_run_record(hermes_home, "legacy-run")

    with sqlite3.connect(paths.registry_db) as db:
        after_columns = db.execute("PRAGMA table_info(runs)").fetchall()
        after_tables = db.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name").fetchall()
    assert after_columns == before_columns
    assert after_tables == before_tables
    assert [record.run_id for record in listed] == ["legacy-run"]
    assert shown is not None
    assert shown.run_id == "legacy-run"
    assert shown.origin_surface == "unknown"
    assert shown.artifact_paths == ()


def test_registry_upsert_refuses_record_paths_outside_profile_before_creating_state(tmp_path: Path) -> None:
    hermes_home = tmp_path / "profile-home"
    outside_run = tmp_path / "outside-profile" / "run-1"
    record = replace(
        _sample_record(hermes_home, "outside-path"),
        run_dir=outside_run,
        brief_path=outside_run / "brief.md",
        result_path=outside_run / "result.md",
        envelope_path=outside_run / "envelope.json",
        events_path=outside_run / "events.ndjson",
        artifact_paths=(outside_run / "artifacts" / "finding.md",),
    )

    with pytest.raises(ValueError, match="record_path_not_confined"):
        upsert_run_record(hermes_home, record)

    assert not (hermes_home / "state" / "claude-code-runtime").exists()
    assert list_run_records(hermes_home) == []
    assert get_run_record(hermes_home, "outside-path") is None


def test_registry_upsert_refuses_individual_pointer_escape_before_creating_state(tmp_path: Path) -> None:
    hermes_home = tmp_path / "profile-home"
    run_dir = hermes_home / "artifacts" / "claude-code-runtime" / "runs" / "run-1"
    outside_result = tmp_path / "outside-profile" / "result.md"
    record = replace(
        _sample_record(hermes_home, "pointer-escape"),
        run_dir=run_dir,
        result_path=outside_result,
    )

    with pytest.raises(ValueError, match="record_path_not_confined"):
        upsert_run_record(hermes_home, record)

    assert not (hermes_home / "state" / "claude-code-runtime").exists()
    assert get_run_record(hermes_home, "pointer-escape") is None


def test_registry_upsert_accepts_attempt_run_dir_inside_profile(tmp_path: Path) -> None:
    hermes_home = tmp_path / "profile-home"
    attempt_dir = hermes_home / "artifacts" / "claude-code-runtime" / "runs" / "run-1" / "attempts" / "2"
    record = replace(
        _sample_record(hermes_home, "attempt-run"),
        run_dir=attempt_dir,
        brief_path=attempt_dir / "brief.md",
        result_path=attempt_dir / "result.md",
        envelope_path=attempt_dir / "envelope.json",
        events_path=attempt_dir / "events.ndjson",
        artifact_paths=(attempt_dir / "artifacts" / "finding.md",),
    )

    upsert_run_record(hermes_home, record)

    assert get_run_record(hermes_home, "attempt-run") == record


def test_registry_upsert_refuses_symlinked_state_dir_without_outside_mutation(tmp_path: Path) -> None:
    hermes_home = tmp_path / "profile-home"
    paths = paths_for_home(hermes_home)
    outside = tmp_path / "outside-state"
    outside.mkdir()
    paths.state_dir.parent.mkdir(parents=True)
    paths.state_dir.symlink_to(outside, target_is_directory=True)

    with pytest.raises(ValueError, match="registry_path_not_confined"):
        upsert_run_record(hermes_home, _sample_record(hermes_home, "symlink-state"))

    assert not (outside / "registry.sqlite").exists()
    assert list_run_records(hermes_home) == []
    assert get_run_record(hermes_home, "symlink-state") is None


def test_registry_read_and_write_ignore_symlinked_registry_file(tmp_path: Path) -> None:
    hermes_home = tmp_path / "profile-home"
    paths = paths_for_home(hermes_home)
    outside = tmp_path / "outside-registry"
    outside.mkdir()
    foreign_db = outside / "foreign.sqlite"
    with sqlite3.connect(foreign_db) as db:
        db.execute(
            """
            CREATE TABLE runs (
              run_id TEXT PRIMARY KEY,
              created_at TEXT NOT NULL,
              status TEXT NOT NULL,
              tier TEXT NOT NULL,
              model_requested TEXT NOT NULL,
              run_dir TEXT NOT NULL
            )
            """
        )
        db.execute(
            """
            INSERT INTO runs(run_id, created_at, status, tier, model_requested, run_dir)
            VALUES ('foreign-run', '2026-06-14T00:00:00Z', 'succeeded', 'T1', 'opus', '/outside/run')
            """
        )
    paths.state_dir.mkdir(parents=True)
    paths.registry_db.symlink_to(foreign_db)

    assert list_run_records(hermes_home) == []
    assert get_run_record(hermes_home, "foreign-run") is None
    with pytest.raises(ValueError, match="registry_path_not_confined"):
        upsert_run_record(hermes_home, _sample_record(hermes_home, "local-run"))

    with sqlite3.connect(foreign_db) as db:
        run_ids = [row[0] for row in db.execute("SELECT run_id FROM runs ORDER BY run_id").fetchall()]
        metadata_tables = db.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'metadata'").fetchall()
    assert run_ids == ["foreign-run"]
    assert metadata_tables == []
