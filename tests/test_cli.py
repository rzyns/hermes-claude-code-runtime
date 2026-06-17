from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys


PLUGIN_ROOT = Path(__file__).resolve().parents[1]


def test_module_cli_status_prints_read_only_paths(tmp_path: Path) -> None:
    env = {"PYTHONPATH": str(PLUGIN_ROOT), "HERMES_HOME": str(tmp_path / "profile-home")}

    cp = subprocess.run(
        [sys.executable, "-m", "claude_code_runtime.cli", "status"],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        check=False,
    )

    assert cp.returncode == 0, cp.stderr
    payload = json.loads(cp.stdout)
    assert payload["ok"] is True
    assert payload["effect"] == "read_only"
    assert payload["registry_db"].endswith("state/claude-code-runtime/registry.sqlite")
    assert not (tmp_path / "profile-home" / "state").exists()


def test_cli_fake_run_records_registry_and_list_show_read_it(tmp_path: Path) -> None:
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
print(json.dumps({'is_error': False, 'result': 'CLI_FAKE_OK', 'session_id': 'sess-cli'}))
""",
        encoding="utf-8",
    )
    fake_claude.chmod(0o755)
    packet = tmp_path / "packet.md"
    packet.write_text("curated input\n", encoding="utf-8")
    env = {"PYTHONPATH": str(PLUGIN_ROOT), "HERMES_HOME": str(hermes_home)}

    run = subprocess.run(
        [
            sys.executable,
            "-m",
            "claude_code_runtime.cli",
            "run",
            "--tier",
            "T1",
            "--brief",
            "Review the curated packet.",
            "--run-id",
            "cli-fake-run",
            "--input-artifact",
            str(packet),
            "--claude-bin",
            str(fake_claude),
            "--execute",
            "--live-enabled",
            "--yes",
        ],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        check=False,
    )

    assert run.returncode == 0, run.stderr
    run_payload = json.loads(run.stdout)
    assert run_payload["ok"] is True
    assert run_payload["status"] == "succeeded"
    assert run_payload["effect"] == "executed"
    assert run_payload["recorded"] is True
    assert run_payload["run_id"] == "cli-fake-run"
    run_dir = Path(run_payload["run_dir"])
    assert (run_dir / "result.md").read_text(encoding="utf-8") == "CLI_FAKE_OK\n"

    listed = subprocess.run(
        [sys.executable, "-m", "claude_code_runtime.cli", "list"],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        check=False,
    )
    assert listed.returncode == 0, listed.stderr
    list_payload = json.loads(listed.stdout)
    assert list_payload["ok"] is True
    assert list_payload["effect"] == "read_only"
    assert [item["run_id"] for item in list_payload["runs"]] == ["cli-fake-run"]
    assert list_payload["runs"][0]["claude_session_id"] == "sess-cli"
    assert "Review the curated packet" not in json.dumps(list_payload)

    shown = subprocess.run(
        [sys.executable, "-m", "claude_code_runtime.cli", "show", "cli-fake-run"],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        check=False,
    )
    assert shown.returncode == 0, shown.stderr
    show_payload = json.loads(shown.stdout)
    assert show_payload["ok"] is True
    assert show_payload["effect"] == "read_only"
    assert show_payload["run"]["run_id"] == "cli-fake-run"
    assert show_payload["run"]["result_path"].endswith("result.md")
    assert "HERMES_RUN_TOKEN" not in json.dumps(show_payload)
    assert "Review the curated packet" not in json.dumps(show_payload)


def test_cli_list_show_and_dry_run_do_not_initialize_profile_state(tmp_path: Path) -> None:
    hermes_home = tmp_path / "profile-home"
    env = {"PYTHONPATH": str(PLUGIN_ROOT), "HERMES_HOME": str(hermes_home)}

    listed = subprocess.run(
        [sys.executable, "-m", "claude_code_runtime.cli", "list"],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        check=False,
    )
    assert listed.returncode == 0, listed.stderr
    assert json.loads(listed.stdout) == {"ok": True, "effect": "read_only", "runs": []}
    assert not hermes_home.exists()

    shown = subprocess.run(
        [sys.executable, "-m", "claude_code_runtime.cli", "show", "missing-run"],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        check=False,
    )
    assert shown.returncode == 0, shown.stderr
    assert json.loads(shown.stdout) == {"ok": False, "effect": "read_only", "run": None}
    assert not hermes_home.exists()

    planned = subprocess.run(
        [
            sys.executable,
            "-m",
            "claude_code_runtime.cli",
            "run",
            "--tier",
            "T0",
            "--brief",
            "Plan only.",
            "--run-id",
            "dry-run-plan",
        ],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        check=False,
    )
    assert planned.returncode == 0, planned.stderr
    payload = json.loads(planned.stdout)
    assert payload["ok"] is True
    assert payload["status"] == "dry_run"
    assert payload["effect"] == "dry_run"
    assert payload["recorded"] is False
    assert not hermes_home.exists()
    assert not Path(payload["run_dir"]).exists()

    invalid = subprocess.run(
        [
            sys.executable,
            "-m",
            "claude_code_runtime.cli",
            "run",
            "--tier",
            "T0",
            "--brief",
            "Plan only.",
            "--run-id",
            "..",
        ],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        check=False,
    )
    assert invalid.returncode == 0, invalid.stderr
    invalid_payload = json.loads(invalid.stdout)
    assert invalid_payload["ok"] is False
    assert invalid_payload["status"] == "refused"
    assert invalid_payload["failure_reason"] == "invalid_run_id"
    assert invalid_payload["run_id"] == "invalid-run-id"
    assert ".." not in Path(invalid_payload["run_dir"]).parts
    assert not hermes_home.exists()
    assert not Path(invalid_payload["run_dir"]).exists()


def test_cli_refused_symlink_execution_does_not_record_foreign_metadata(tmp_path: Path) -> None:
    hermes_home = tmp_path / "profile-home"
    outside = tmp_path / "outside-profile"
    outside.mkdir()
    (outside / "metadata.json").write_text(
        json.dumps(
            {
                "run_id": "foreign-run",
                "created_at": "2026-06-14T00:00:00Z",
                "status": "succeeded",
                "permission_tier": "T1",
                "model": "opus",
                "effort": "high",
            }
        ),
        encoding="utf-8",
    )
    symlink_run = hermes_home / "artifacts" / "claude-code-runtime" / "runs" / "symlink-run"
    symlink_run.parent.mkdir(parents=True)
    symlink_run.symlink_to(outside, target_is_directory=True)
    fake_claude = tmp_path / "claude"
    fake_claude.write_text("#!/usr/bin/env python3\nraise SystemExit('should not run')\n", encoding="utf-8")
    fake_claude.chmod(0o755)
    env = {"PYTHONPATH": str(PLUGIN_ROOT), "HERMES_HOME": str(hermes_home)}

    refused = subprocess.run(
        [
            sys.executable,
            "-m",
            "claude_code_runtime.cli",
            "run",
            "--tier",
            "T1",
            "--brief",
            "Plan only.",
            "--run-id",
            "symlink-run",
            "--claude-bin",
            str(fake_claude),
            "--execute",
            "--live-enabled",
            "--yes",
        ],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        check=False,
    )

    assert refused.returncode == 0, refused.stderr
    payload = json.loads(refused.stdout)
    assert payload["ok"] is False
    assert payload["status"] == "refused"
    assert payload["failure_reason"] == "run_dir_not_confined"
    assert payload["recorded"] is False
    assert not (hermes_home / "state" / "claude-code-runtime").exists()


def test_cli_execute_refuses_registry_path_escape_before_invoking_fake_claude(tmp_path: Path) -> None:
    hermes_home = tmp_path / "profile-home"
    paths_state = hermes_home / "state" / "claude-code-runtime"
    outside = tmp_path / "outside-state"
    outside.mkdir()
    paths_state.parent.mkdir(parents=True)
    paths_state.symlink_to(outside, target_is_directory=True)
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
    env = {"PYTHONPATH": str(PLUGIN_ROOT), "HERMES_HOME": str(hermes_home)}

    refused = subprocess.run(
        [
            sys.executable,
            "-m",
            "claude_code_runtime.cli",
            "run",
            "--tier",
            "T1",
            "--brief",
            "Plan only.",
            "--run-id",
            "registry-escape",
            "--claude-bin",
            str(fake_claude),
            "--execute",
            "--live-enabled",
            "--yes",
        ],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        check=False,
    )

    assert refused.returncode == 0, refused.stderr
    payload = json.loads(refused.stdout)
    assert payload["ok"] is False
    assert payload["status"] == "refused"
    assert payload["failure_reason"] == "registry_path_not_confined"
    assert payload["recorded"] is False
    assert not fake_marker.exists()
    assert not (outside / "registry.sqlite").exists()
