from __future__ import annotations

import argparse
import json
import logging
import os
from pathlib import Path
from typing import Any

from claude_code_runtime.models import ReviewRunRequest
from claude_code_runtime.registry import RunRecord, get_run_record, list_run_records, paths_for_home
from claude_code_runtime.runner_adapter import RunnerAdapter

logger = logging.getLogger(__name__)


def _status_tool(args: dict[str, Any] | None = None, **_: Any) -> str:
    """Return read-only profile-scoped path metadata without initializing state."""
    hermes_home = os.environ.get("HERMES_HOME", os.path.expanduser("~/.hermes"))
    paths = paths_for_home(hermes_home)
    return json.dumps(
        {
            "ok": True,
            "effect": "read_only",
            "registry_db": str(paths.registry_db),
            "runs_dir": str(paths.runs_dir),
        },
        ensure_ascii=False,
    )


def _review_dry_run_tool(args: dict[str, Any] | None = None, **_: Any) -> str:
    """Plan a T0/T1 review without creating state or invoking Claude Code."""
    data = args or {}
    hermes_home = os.environ.get("HERMES_HOME", os.path.expanduser("~/.hermes"))
    try:
        _require_fields(data, ("tier", "brief", "run_id"))
        tier = str(data["tier"])
        if tier not in {"T0", "T1"}:
            raise ValueError("unsupported_tier")
        request = ReviewRunRequest(
            tier=tier,
            brief=str(data.get("brief", "")),
            workspace=Path(str(data["workspace"])) if data.get("workspace") else None,
            run_id=str(data.get("run_id", "review-dry-run")),
            model=str(data.get("model", "opus")),
            effort=str(data.get("effort", "high")),
        )
        result = RunnerAdapter(hermes_home=hermes_home).run_review(request, execute=False)
        payload = {
            "ok": result.status == "dry_run",
            "status": result.status,
            "effect": result.effect,
            "failure_reason": result.failure_reason,
            "run_id": result.run_dir.name,
            "run_dir": str(result.run_dir),
            "tier": request.tier,
            "model_requested": request.model,
            "effort": request.effort,
            "recorded": False,
            "safety": {
                "live_execution": False,
                "state_created": False,
                "registry_write": False,
            },
        }
    except Exception as exc:  # defensive model-callable boundary: return bounded JSON, not traceback
        payload = {
            "ok": False,
            "status": "refused",
            "effect": "refused",
            "failure_reason": str(exc),
            "recorded": False,
        }
    return json.dumps(payload, ensure_ascii=False)


def _list_runs_tool(args: dict[str, Any] | None = None, **_: Any) -> str:
    """List registry metadata without initializing state or exposing raw prompts."""
    data = args or {}
    hermes_home = os.environ.get("HERMES_HOME", os.path.expanduser("~/.hermes"))
    try:
        limit = int(data.get("limit", 50))
    except (TypeError, ValueError):
        limit = 50
    limit = max(1, min(limit, 50))
    records = list_run_records(hermes_home, limit=limit)
    return json.dumps(
        {"ok": True, "effect": "read_only", "runs": [_record_to_dict(record, summary=True) for record in records]},
        ensure_ascii=False,
    )


def _show_run_tool(args: dict[str, Any] | None = None, **_: Any) -> str:
    """Show one registry metadata record without initializing state or exposing raw prompts."""
    data = args or {}
    hermes_home = os.environ.get("HERMES_HOME", os.path.expanduser("~/.hermes"))
    run_id = str(data.get("run_id", ""))
    record = get_run_record(hermes_home, run_id) if run_id else None
    return json.dumps(
        {
            "ok": record is not None,
            "effect": "read_only",
            "run": _record_to_dict(record, summary=False) if record is not None else None,
        },
        ensure_ascii=False,
    )


def _require_fields(data: dict[str, Any], field_names: tuple[str, ...]) -> None:
    for field_name in field_names:
        if field_name not in data or data[field_name] is None:
            raise ValueError(f"missing_required_field:{field_name}")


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


def _setup_cli(parser: argparse.ArgumentParser) -> None:
    from claude_code_runtime.cli import setup_parser

    setup_parser(parser)


def _cli_handler(args: argparse.Namespace) -> None:
    from claude_code_runtime.cli import main

    main(args)


def register(ctx) -> None:
    """Register read-only discovery surfaces without mutating profile state."""
    try:
        ctx.register_tool(
            name="claude_code_runtime_status",
            toolset="claude_code_runtime",
            schema={
                "name": "claude_code_runtime_status",
                "description": "Return read-only Claude Code runtime plugin path/status metadata.",
                "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
            },
            handler=lambda args, **kwargs: _status_tool(args, **kwargs),
        )
        ctx.register_tool(
            name="claude_code_runtime_review_dry_run",
            toolset="claude_code_runtime",
            schema={
                "name": "claude_code_runtime_review_dry_run",
                "description": "Plan a T0/T1 Claude Code review/analyze run without executing Claude Code or writing registry state.",
                "parameters": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["tier", "brief", "run_id"],
                    "properties": {
                        "tier": {"type": "string", "enum": ["T0", "T1"]},
                        "brief": {"type": "string", "maxLength": 12000},
                        "run_id": {"type": "string", "pattern": "^[A-Za-z0-9_.-]+$"},
                        "model": {"type": "string", "default": "opus"},
                        "effort": {"type": "string", "default": "high"},
                        "workspace": {"type": "string"},
                    },
                },
            },
            handler=lambda args, **kwargs: _review_dry_run_tool(args, **kwargs),
        )
        ctx.register_tool(
            name="claude_code_runtime_list_runs",
            toolset="claude_code_runtime",
            schema={
                "name": "claude_code_runtime_list_runs",
                "description": "List profile-scoped Claude Code runtime run metadata without creating state or exposing raw prompts.",
                "parameters": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 50},
                    },
                },
            },
            handler=lambda args, **kwargs: _list_runs_tool(args, **kwargs),
        )
        ctx.register_tool(
            name="claude_code_runtime_show_run",
            toolset="claude_code_runtime",
            schema={
                "name": "claude_code_runtime_show_run",
                "description": "Show one profile-scoped Claude Code runtime run metadata record without creating state or exposing raw prompts.",
                "parameters": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["run_id"],
                    "properties": {
                        "run_id": {"type": "string", "pattern": "^[A-Za-z0-9_.-]+$"},
                    },
                },
            },
            handler=lambda args, **kwargs: _show_run_tool(args, **kwargs),
        )
    except AttributeError:
        logger.debug("claude-code-runtime: PluginContext has no register_tool; skipping tool registration")

    try:
        ctx.register_cli_command(
            name="claude-code",
            help="Inspect and run delegated Claude Code runtime workflows",
            description="Delegated Claude Code runtime operations with profile-scoped evidence.",
            setup_fn=_setup_cli,
            handler_fn=_cli_handler,
        )
    except AttributeError:
        logger.debug("claude-code-runtime: PluginContext has no register_cli_command; skipping CLI registration")
