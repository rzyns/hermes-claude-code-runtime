from __future__ import annotations

from pathlib import Path
import json
import sys

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN_ROOT))

import claude_code_runtime_plugin as plugin
from claude_code_runtime.registry import RunRecord, upsert_run_record


LIST_RUNS_TOOL = "claude_code_runtime_list_runs"
REVIEW_DRY_RUN_TOOL = "claude_code_runtime_review_dry_run"
SHOW_RUN_TOOL = "claude_code_runtime_show_run"
STATUS_TOOL = "claude_code_runtime_status"


class RecordingContext:
    def __init__(self) -> None:
        self.tools: list[dict[str, object]] = []
        self.cli_commands: list[dict[str, object]] = []
        self.hooks: list[tuple[str, object]] = []

    def register_tool(self, **kwargs: object) -> None:
        self.tools.append(kwargs)

    def register_cli_command(self, **kwargs: object) -> None:
        self.cli_commands.append(kwargs)

    def register_hook(self, name: str, handler: object) -> None:
        self.hooks.append((name, handler))


def test_register_is_advisory_and_does_not_touch_live_profile(tmp_path: Path, monkeypatch) -> None:
    hermes_home = tmp_path / "default-profile"
    hermes_home.mkdir()
    sentinel = hermes_home / "config.yaml"
    sentinel.write_text("sentinel: keep\n", encoding="utf-8")
    monkeypatch.setenv("HERMES_HOME", str(hermes_home))

    ctx = RecordingContext()

    plugin.register(ctx)

    assert sentinel.read_text(encoding="utf-8") == "sentinel: keep\n"
    assert not (hermes_home / "state" / "claude-code-runtime").exists()
    assert ctx.hooks == []
    assert [cmd["name"] for cmd in ctx.cli_commands] == ["claude-code"]
    assert [tool["name"] for tool in ctx.tools] == [STATUS_TOOL, REVIEW_DRY_RUN_TOOL, LIST_RUNS_TOOL, SHOW_RUN_TOOL]


def _sample_record(hermes_home: Path) -> RunRecord:
    run_dir = hermes_home / "artifacts" / "claude-code-runtime" / "runs" / "tool-recorded-run"
    return RunRecord(
        run_id="tool-recorded-run",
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


def test_model_callable_review_dry_run_tool_is_schema_and_handler_safe(tmp_path: Path, monkeypatch) -> None:
    hermes_home = tmp_path / "default-profile"
    hermes_home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(hermes_home))
    marker = tmp_path / "claude-called"

    ctx = RecordingContext()
    plugin.register(ctx)

    tool = next(tool for tool in ctx.tools if tool["name"] == REVIEW_DRY_RUN_TOOL)
    parameters = tool["schema"]["parameters"]  # type: ignore[index]
    assert parameters["additionalProperties"] is False
    assert set(parameters["properties"]) == {"tier", "brief", "run_id", "model", "effort", "workspace"}
    assert "execute" not in parameters["properties"]
    assert "claude_bin" not in parameters["properties"]
    assert "live_enabled" not in parameters["properties"]

    payload = tool["handler"](  # type: ignore[index,operator]
        {
            "tier": "T1",
            "brief": "Review the packet. HERMES_RUN_TOKEN=super-secret-token-value",
            "run_id": "tool-dry-run",
            "model": "opus",
            "effort": "high",
            "workspace": "/workspace/project",
            "execute": True,
            "live_enabled": True,
            "claude_bin": str(marker),
        }
    )

    data = __import__("json").loads(payload)
    assert data["ok"] is True
    assert data["status"] == "dry_run"
    assert data["effect"] == "dry_run"
    assert data["recorded"] is False
    assert data["run_id"] == "tool-dry-run"
    assert "super-secret-token-value" not in payload
    assert not (hermes_home / "state" / "claude-code-runtime").exists()
    assert not Path(data["run_dir"]).exists()
    assert not marker.exists()

    invalid_payload = tool["handler"](  # type: ignore[index,operator]
        {"tier": "T1", "brief": "Plan only.", "run_id": ".."}
    )
    invalid_data = __import__("json").loads(invalid_payload)
    assert invalid_data["ok"] is False
    assert invalid_data["status"] == "refused"
    assert invalid_data["failure_reason"] == "invalid_run_id"
    assert invalid_data["run_id"] == "invalid-run-id"
    assert ".." not in Path(invalid_data["run_dir"]).parts
    assert not (hermes_home / "state" / "claude-code-runtime").exists()
    assert not Path(invalid_data["run_dir"]).exists()

    missing_brief_payload = tool["handler"]({"tier": "T1", "run_id": "missing-brief"})  # type: ignore[index,operator]
    missing_brief_data = json.loads(missing_brief_payload)
    assert missing_brief_data["ok"] is False
    assert missing_brief_data["status"] == "refused"
    assert missing_brief_data["failure_reason"] == "missing_required_field:brief"
    assert missing_brief_data["recorded"] is False
    assert "missing-brief" not in missing_brief_payload
    assert not (hermes_home / "state" / "claude-code-runtime").exists()

    unsupported_tier_payload = tool["handler"](  # type: ignore[index,operator]
        {
            "tier": "T3 HERMES_RUN_TOKEN=super-secret-token-value",
            "brief": "Plan only.",
            "run_id": "unsupported-tier-run",
        }
    )
    unsupported_tier_data = json.loads(unsupported_tier_payload)
    assert unsupported_tier_data["ok"] is False
    assert unsupported_tier_data["status"] == "refused"
    assert unsupported_tier_data["effect"] == "refused"
    assert unsupported_tier_data["failure_reason"] == "unsupported_tier"
    assert unsupported_tier_data["recorded"] is False
    assert "HERMES_RUN_TOKEN" not in unsupported_tier_payload
    assert "super-secret-token-value" not in unsupported_tier_payload
    assert "unsupported-tier-run" not in unsupported_tier_payload
    assert "Plan only" not in unsupported_tier_payload
    assert not (hermes_home / "state" / "claude-code-runtime").exists()


def test_model_callable_registry_list_show_tools_are_read_only_and_bounded(tmp_path: Path, monkeypatch) -> None:
    hermes_home = tmp_path / "default-profile"
    monkeypatch.setenv("HERMES_HOME", str(hermes_home))

    ctx = RecordingContext()
    plugin.register(ctx)
    list_tool = next(tool for tool in ctx.tools if tool["name"] == LIST_RUNS_TOOL)
    show_tool = next(tool for tool in ctx.tools if tool["name"] == SHOW_RUN_TOOL)

    list_params = list_tool["schema"]["parameters"]  # type: ignore[index]
    show_params = show_tool["schema"]["parameters"]  # type: ignore[index]
    assert list_params["additionalProperties"] is False
    assert set(list_params["properties"]) == {"limit"}
    assert show_params["additionalProperties"] is False
    assert set(show_params["properties"]) == {"run_id"}
    assert show_params["required"] == ["run_id"]
    assert "execute" not in list_params["properties"]
    assert "execute" not in show_params["properties"]

    empty_list = json.loads(list_tool["handler"]({"limit": 5, "execute": True}))  # type: ignore[index,operator]
    missing_show = json.loads(show_tool["handler"]({"run_id": "missing", "execute": True}))  # type: ignore[index,operator]
    assert empty_list == {"ok": True, "effect": "read_only", "runs": []}
    assert missing_show == {"ok": False, "effect": "read_only", "run": None}
    assert not hermes_home.exists()

    record = _sample_record(hermes_home)
    upsert_run_record(hermes_home, record)

    listed = json.loads(list_tool["handler"]({"limit": 50, "brief": "raw prompt HERMES_RUN_TOKEN=super-secret-token-value"}))  # type: ignore[index,operator]
    shown = json.loads(show_tool["handler"]({"run_id": record.run_id, "brief": "raw prompt HERMES_RUN_TOKEN=super-secret-token-value"}))  # type: ignore[index,operator]

    assert listed["ok"] is True
    assert listed["effect"] == "read_only"
    assert [run["run_id"] for run in listed["runs"]] == [record.run_id]
    assert shown["ok"] is True
    assert shown["effect"] == "read_only"
    assert shown["run"]["run_id"] == record.run_id
    assert shown["run"]["result_path"].endswith("result.md")
    serialized = json.dumps({"listed": listed, "shown": shown})
    assert "super-secret-token-value" not in serialized
    assert "raw prompt" not in serialized
