from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any

from .models import ReviewRunRequest
from .registry import (
    RunRecord,
    assert_registry_paths_confined,
    get_run_record,
    list_run_records,
    paths_for_home,
    upsert_run_record,
)
from .runner_adapter import AdapterRunResult, INVALID_RUN_ID_SENTINEL, RunnerAdapter, validate_run_id


def setup_parser(parser: argparse.ArgumentParser) -> None:
    sub = parser.add_subparsers(dest="claude_code_command")
    sub.required = True

    status = sub.add_parser("status", help="Show Claude Code runtime plugin paths without initializing them")
    status.set_defaults(func=main)

    run = sub.add_parser("run", help="Run or dry-run a T0/T1 Claude Code runtime review")
    run.add_argument("--tier", choices=("T0", "T1"), required=True)
    brief = run.add_mutually_exclusive_group(required=True)
    brief.add_argument("--brief", help="Brief text. Stored only in the run artifact directory for executed runs.")
    brief.add_argument("--brief-file", type=Path, help="Path to a brief file to read for the run.")
    run.add_argument("--run-id", required=True, help="Run id matching [A-Za-z0-9_.-]+")
    run.add_argument("--workspace", type=Path, help="Optional workspace path recorded as metadata only")
    run.add_argument("--input-artifact", action="append", default=[], type=Path, help="Curated input artifact to copy into the run")
    run.add_argument("--model", default="opus", help="Claude Code --model value to pass through when executing")
    run.add_argument("--effort", default="high")
    run.add_argument("--max-turns", type=int, default=8)
    run.add_argument("--max-budget-usd", type=float, default=1.0)
    run.add_argument("--timeout-seconds", type=int, default=900)
    run.add_argument("--claude-bin", default="claude", help="Claude CLI binary path; tests may pass a fake executable")
    run.add_argument("--execute", action="store_true", help="Request execution. Omit for dry-run/no-state planning.")
    run.add_argument("--live-enabled", action="store_true", help="Enable the adapter live gate for this invocation.")
    run.add_argument("--yes", action="store_true", help="Confirm that execution may invoke Claude Code and spend quota.")
    run.set_defaults(func=main)

    list_cmd = sub.add_parser("list", help="List profile-scoped run registry records without initializing state")
    list_cmd.add_argument("--limit", type=int, default=50)
    list_cmd.set_defaults(func=main)

    show = sub.add_parser("show", help="Show one profile-scoped run registry record without initializing state")
    show.add_argument("run_id")
    show.set_defaults(func=main)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="claude-code-runtime")
    setup_parser(parser)
    return parser


def main(args: argparse.Namespace) -> int:
    command = args.claude_code_command
    if command == "status":
        _print_json(_status_payload())
        return 0
    if command == "run":
        _print_json(_run_payload(args))
        return 0
    if command == "list":
        _print_json(_list_payload(args))
        return 0
    if command == "show":
        _print_json(_show_payload(args))
        return 0
    raise ValueError(f"unknown claude-code-runtime command: {command}")


def run(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    result = args.func(args)
    return int(result or 0)


def _status_payload() -> dict[str, Any]:
    hermes_home = _hermes_home()
    paths = paths_for_home(hermes_home)
    return {
        "ok": True,
        "effect": "read_only",
        "registry_db": str(paths.registry_db),
        "runs_dir": str(paths.runs_dir),
    }


def _run_payload(args: argparse.Namespace) -> dict[str, Any]:
    hermes_home = _hermes_home()
    brief = args.brief if args.brief is not None else args.brief_file.read_text(encoding="utf-8")
    request = ReviewRunRequest(
        tier=args.tier,
        brief=brief,
        workspace=args.workspace,
        run_id=args.run_id,
        model=args.model,
        effort=args.effort,
        max_turns=args.max_turns,
        max_budget_usd=args.max_budget_usd,
    )

    if args.execute and not (args.live_enabled and args.yes):
        try:
            planned_run_id = validate_run_id(args.run_id)
            failure_reason = "live_execution_confirmation_required"
        except ValueError:
            planned_run_id = INVALID_RUN_ID_SENTINEL
            failure_reason = "invalid_run_id"
        planned_dir = paths_for_home(hermes_home).runs_dir / planned_run_id
        result = AdapterRunResult(
            status="refused",
            effect="refused",
            run_dir=planned_dir,
            failure_reason=failure_reason,
        )
        return _result_payload(result, recorded=False, registry_db=str(paths_for_home(hermes_home).registry_db))

    if args.execute:
        try:
            planned_run_id = validate_run_id(args.run_id)
        except ValueError:
            planned_run_id = INVALID_RUN_ID_SENTINEL
            failure_reason = "invalid_run_id"
        else:
            try:
                assert_registry_paths_confined(hermes_home, include_artifacts=True)
            except ValueError:
                failure_reason = "registry_path_not_confined"
            else:
                failure_reason = None
        if failure_reason is not None:
            result = AdapterRunResult(
                status="refused",
                effect="refused",
                run_dir=paths_for_home(hermes_home).runs_dir / planned_run_id,
                failure_reason=failure_reason,
            )
            return _result_payload(result, recorded=False, registry_db=str(paths_for_home(hermes_home).registry_db))

    result = RunnerAdapter(
        hermes_home=hermes_home,
        claude_bin=args.claude_bin,
        live_enabled=bool(args.live_enabled and args.yes),
        timeout_seconds=args.timeout_seconds,
    ).run_review(
        request,
        execute=bool(args.execute),
        input_artifacts=tuple(args.input_artifact),
    )

    record = None
    if (
        args.execute
        and result.effect == "executed"
        and _recordable_run_dir(hermes_home, result.run_dir)
        and result.run_dir.exists()
        and (result.run_dir / "metadata.json").is_file()
    ):
        record = _record_from_run_dir(
            hermes_home=hermes_home,
            request=request,
            result=result,
            origin_surface="cli",
        )
        upsert_run_record(hermes_home, record)
    return _result_payload(result, recorded=record is not None, registry_db=str(paths_for_home(hermes_home).registry_db))


def _list_payload(args: argparse.Namespace) -> dict[str, Any]:
    records = list_run_records(_hermes_home(), limit=args.limit)
    return {"ok": True, "effect": "read_only", "runs": [_record_to_dict(record, summary=True) for record in records]}


def _show_payload(args: argparse.Namespace) -> dict[str, Any]:
    record = get_run_record(_hermes_home(), args.run_id)
    return {
        "ok": record is not None,
        "effect": "read_only",
        "run": _record_to_dict(record, summary=False) if record is not None else None,
    }


def _record_from_run_dir(
    *,
    hermes_home: Path,
    request: ReviewRunRequest,
    result: AdapterRunResult,
    origin_surface: str,
) -> RunRecord:
    metadata = _read_json(result.run_dir / "metadata.json")
    run_id = str(metadata.get("run_id") or request.run_id or result.run_dir.name)
    model_usage = metadata.get("model_usage")
    model_resolved = _model_resolved(model_usage)
    artifacts_dir = result.run_dir / "artifacts"
    artifact_paths = tuple(sorted(path for path in artifacts_dir.rglob("*") if path.is_file())) if artifacts_dir.exists() else ()
    return RunRecord(
        run_id=run_id,
        created_at=str(metadata.get("created_at") or ""),
        completed_at=_optional_str(metadata.get("completed_at")),
        status=str(metadata.get("status") or result.status),
        failure_reason=_optional_str(metadata.get("failure_reason") or result.failure_reason),
        origin_profile=os.environ.get("HERMES_PROFILE"),
        origin_surface=origin_surface,
        origin_session_id=os.environ.get("HERMES_SESSION_ID"),
        origin_message_id=os.environ.get("HERMES_MESSAGE_ID"),
        kanban_task_id=os.environ.get("HERMES_KANBAN_TASK_ID"),
        workspace=str(request.workspace) if request.workspace is not None else None,
        claude_session_id=_optional_str(metadata.get("session_id") or result.session_id),
        claude_code_version=_optional_str(metadata.get("claude_code_version")),
        model_requested=str(metadata.get("model") or request.model),
        model_resolved=model_resolved,
        effort=str(metadata.get("effort") or request.effort),
        tier=str(metadata.get("permission_tier") or request.tier),
        run_dir=result.run_dir,
        brief_path=_existing_path(result.run_dir / "brief.md"),
        result_path=_existing_path(result.run_dir / "result.md"),
        envelope_path=_existing_path(result.run_dir / "envelope.json"),
        events_path=_existing_path(result.run_dir / "events.ndjson"),
        artifact_paths=artifact_paths,
        total_cost_usd=_optional_float(metadata.get("total_cost_usd")),
        duration_ms=_optional_int(metadata.get("duration_ms")),
    )


def _result_payload(result: AdapterRunResult, *, recorded: bool, registry_db: str) -> dict[str, Any]:
    return {
        "ok": result.status not in {"failed", "refused"},
        "status": result.status,
        "effect": result.effect,
        "failure_reason": result.failure_reason,
        "run_id": result.run_dir.name,
        "run_dir": str(result.run_dir),
        "session_id": result.session_id,
        "recorded": recorded,
        "registry_db": registry_db,
    }


def _recordable_run_dir(hermes_home: Path, run_dir: Path) -> bool:
    runs_root = paths_for_home(hermes_home).runs_dir.resolve(strict=False)
    if run_dir.is_symlink():
        return False
    return run_dir.resolve(strict=False).is_relative_to(runs_root)


def _record_to_dict(record: RunRecord, *, summary: bool) -> dict[str, Any]:
    data: dict[str, Any] = {
        "run_id": record.run_id,
        "created_at": record.created_at,
        "completed_at": record.completed_at,
        "status": record.status,
        "failure_reason": record.failure_reason,
        "origin_profile": record.origin_profile,
        "origin_surface": record.origin_surface,
        "workspace": record.workspace,
        "claude_session_id": record.claude_session_id,
        "claude_code_version": record.claude_code_version,
        "model_requested": record.model_requested,
        "model_resolved": record.model_resolved,
        "effort": record.effort,
        "tier": record.tier,
        "run_dir": str(record.run_dir),
        "total_cost_usd": record.total_cost_usd,
        "duration_ms": record.duration_ms,
    }
    if not summary:
        data.update(
            {
                "origin_session_id": record.origin_session_id,
                "origin_message_id": record.origin_message_id,
                "kanban_task_id": record.kanban_task_id,
                "brief_path": str(record.brief_path) if record.brief_path is not None else None,
                "result_path": str(record.result_path) if record.result_path is not None else None,
                "envelope_path": str(record.envelope_path) if record.envelope_path is not None else None,
                "events_path": str(record.events_path) if record.events_path is not None else None,
                "artifact_paths": [str(path) for path in record.artifact_paths],
            }
        )
    return data


def _hermes_home() -> Path:
    return Path(os.environ.get("HERMES_HOME", os.path.expanduser("~/.hermes"))).expanduser()


def _print_json(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False))


def _read_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"expected JSON object in {path}")
    return value


def _existing_path(path: Path) -> Path | None:
    return path if path.exists() else None


def _optional_str(value: Any) -> str | None:
    return str(value) if value is not None else None


def _optional_float(value: Any) -> float | None:
    return float(value) if value is not None else None


def _optional_int(value: Any) -> int | None:
    return int(value) if value is not None else None


def _model_resolved(model_usage: Any) -> str | None:
    if isinstance(model_usage, dict):
        models = sorted(str(key) for key in model_usage.keys())
        return ",".join(models) if models else None
    return None


if __name__ == "__main__":
    raise SystemExit(run())
