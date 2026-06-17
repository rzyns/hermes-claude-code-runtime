from __future__ import annotations

from pathlib import Path
import json
import pytest
import sys

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN_ROOT))

from claude_code_runtime.models import ReviewRunRequest
from claude_code_runtime.runner_adapter import RunnerAdapter


def test_review_adapter_dry_run_plans_profile_scoped_run_without_invoking_claude(tmp_path: Path) -> None:
    hermes_home = tmp_path / "profile-home"
    marker = tmp_path / "claude-was-called"
    fake_claude = tmp_path / "claude"
    fake_claude.write_text(
        "#!/usr/bin/env python3\n"
        "from pathlib import Path\n"
        f"Path({str(marker)!r}).write_text('called')\n",
        encoding="utf-8",
    )
    fake_claude.chmod(0o755)

    result = RunnerAdapter(hermes_home=hermes_home, claude_bin=str(fake_claude)).run_review(
        ReviewRunRequest(tier="T1", brief="Review the curated packet.", run_id="review-dry-run"),
    )

    assert result.status == "dry_run"
    assert result.effect == "dry_run"
    assert result.run_dir == hermes_home / "artifacts" / "claude-code-runtime" / "runs" / "review-dry-run"
    assert result.failure_reason is None
    assert marker.exists() is False
    assert not (hermes_home / "state").exists()
    assert not result.run_dir.exists()


def test_review_adapter_execute_refuses_by_default_without_invoking_claude(tmp_path: Path) -> None:
    hermes_home = tmp_path / "profile-home"
    marker = tmp_path / "claude-was-called"
    fake_claude = tmp_path / "claude"
    fake_claude.write_text(
        "#!/usr/bin/env python3\n"
        "from pathlib import Path\n"
        f"Path({str(marker)!r}).write_text('called')\n",
        encoding="utf-8",
    )
    fake_claude.chmod(0o755)

    result = RunnerAdapter(hermes_home=hermes_home, claude_bin=str(fake_claude)).run_review(
        ReviewRunRequest(tier="T1", brief="Review the curated packet.", run_id="review-refused"),
        execute=True,
    )

    assert result.status == "refused"
    assert result.effect == "refused"
    assert result.failure_reason == "live_execution_disabled"
    assert result.run_dir == hermes_home / "artifacts" / "claude-code-runtime" / "runs" / "review-refused"
    assert marker.exists() is False
    assert not (hermes_home / "state").exists()
    assert not result.run_dir.exists()


def test_review_adapter_explicit_execution_uses_fake_claude_and_plugin_mcp_module(tmp_path: Path) -> None:
    hermes_home = tmp_path / "profile-home"
    fake_claude = tmp_path / "claude"
    fake_claude.write_text(
        """#!/usr/bin/env python3
from __future__ import annotations
import json
import sys
if sys.argv[1:] == ['--version']:
    print('2.1.170 (Claude Code)')
    raise SystemExit(0)
print(json.dumps({'is_error': False, 'result': 'PLUGIN_RUN_OK', 'session_id': 'sess-plugin'}))
""",
        encoding="utf-8",
    )
    fake_claude.chmod(0o755)
    packet = tmp_path / "packet.md"
    packet.write_text("curated input\n", encoding="utf-8")

    result = RunnerAdapter(
        hermes_home=hermes_home,
        claude_bin=str(fake_claude),
        live_enabled=True,
    ).run_review(
        ReviewRunRequest(tier="T1", brief="Review the curated packet.", run_id="review-fake-run"),
        execute=True,
        input_artifacts=(packet,),
    )

    assert result.status == "succeeded"
    assert result.effect == "executed"
    assert result.run_dir == hermes_home / "artifacts" / "claude-code-runtime" / "runs" / "review-fake-run"
    assert (result.run_dir / "result.md").read_text(encoding="utf-8") == "PLUGIN_RUN_OK\n"

    metadata = json.loads((result.run_dir / "metadata.json").read_text(encoding="utf-8"))
    command = json.loads((result.run_dir / "command.json").read_text(encoding="utf-8"))
    mcp_config = json.loads((result.run_dir / "mcp-config.json").read_text(encoding="utf-8"))

    assert metadata["schema_version"] == "hermes-claude-code-runner.v1"
    assert metadata["session_id"] == "sess-plugin"
    assert metadata["permission_tier"] == "T1"
    assert "--mcp-config" in command["argv_redacted"]
    assert "--tools" not in command["argv_redacted"]
    assert mcp_config["mcpServers"]["hermes_run"]["args"] == ["-m", "claude_code_runtime.server"]
    assert (result.run_dir / "input_artifacts" / "packet.md").read_text(encoding="utf-8") == "curated input\n"


def test_review_adapter_refuses_execution_when_run_dir_is_symlink_escape(tmp_path: Path) -> None:
    hermes_home = tmp_path / "profile-home"
    fake_marker = tmp_path / "claude-called"
    fake_claude = tmp_path / "claude"
    fake_claude.write_text(
        "#!/usr/bin/env python3\n"
        "from pathlib import Path\n"
        f"Path({str(fake_marker)!r}).write_text('called')\n"
        "print('{\"is_error\": false, \"result\": \"SHOULD_NOT_RUN\", \"session_id\": \"sess\"}')\n",
        encoding="utf-8",
    )
    fake_claude.chmod(0o755)
    outside = tmp_path / "outside-profile"
    outside.mkdir()
    symlink_run = hermes_home / "artifacts" / "claude-code-runtime" / "runs" / "symlink-run"
    symlink_run.parent.mkdir(parents=True)
    symlink_run.symlink_to(outside, target_is_directory=True)

    result = RunnerAdapter(
        hermes_home=hermes_home,
        claude_bin=str(fake_claude),
        live_enabled=True,
    ).run_review(
        ReviewRunRequest(tier="T1", brief="Review the curated packet.", run_id="symlink-run"),
        execute=True,
    )

    assert result.status == "refused"
    assert result.effect == "refused"
    assert result.failure_reason == "run_dir_not_confined"
    assert result.run_dir == symlink_run
    assert not fake_marker.exists()
    assert not (outside / "brief.md").exists()
    assert not (outside / "metadata.json").exists()


def test_review_adapter_refuses_execution_when_reused_run_attempts_dir_is_symlink_escape(tmp_path: Path) -> None:
    hermes_home = tmp_path / "profile-home"
    fake_marker = tmp_path / "claude-called"
    fake_claude = tmp_path / "claude"
    fake_claude.write_text(
        "#!/usr/bin/env python3\n"
        "from pathlib import Path\n"
        f"Path({str(fake_marker)!r}).write_text('called')\n"
        "print('{\"is_error\": false, \"result\": \"SHOULD_NOT_RUN\", \"session_id\": \"sess\"}')\n",
        encoding="utf-8",
    )
    fake_claude.chmod(0o755)
    reused_run = hermes_home / "artifacts" / "claude-code-runtime" / "runs" / "reused-run"
    reused_run.mkdir(parents=True)
    (reused_run / "previous.txt").write_text("force attempt allocation\n", encoding="utf-8")
    outside = tmp_path / "outside-profile"
    outside.mkdir()
    (reused_run / "attempts").symlink_to(outside, target_is_directory=True)

    result = RunnerAdapter(
        hermes_home=hermes_home,
        claude_bin=str(fake_claude),
        live_enabled=True,
    ).run_review(
        ReviewRunRequest(tier="T1", brief="Review the curated packet.", run_id="reused-run"),
        execute=True,
    )

    assert result.status == "refused"
    assert result.effect == "refused"
    assert result.failure_reason == "run_dir_not_confined"
    assert result.run_dir == reused_run
    assert not fake_marker.exists()
    assert not (outside / "2" / "brief.md").exists()
    assert not (outside / "2" / "metadata.json").exists()


@pytest.mark.parametrize("bad_run_id", [".", "..", ""])
def test_review_adapter_rejects_path_semantic_run_ids_without_state(tmp_path: Path, bad_run_id: str) -> None:
    hermes_home = tmp_path / "profile-home"

    result = RunnerAdapter(hermes_home=hermes_home).run_review(
        ReviewRunRequest(tier="T1", brief="Review the curated packet.", run_id=bad_run_id),
    )

    assert result.status == "refused"
    assert result.effect == "refused"
    assert result.failure_reason == "invalid_run_id"
    assert result.run_dir == hermes_home / "artifacts" / "claude-code-runtime" / "runs" / "invalid-run-id"
    assert not hermes_home.exists()
    assert not result.run_dir.exists()
