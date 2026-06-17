from __future__ import annotations

import json
from pathlib import Path
import sys

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN_ROOT))

from claude_code_runtime.runner import ClaudeCodeRunner, RunConfig


def write_fake_claude(path: Path) -> None:
    path.write_text(
        """#!/usr/bin/env python3
from __future__ import annotations
import json
import sys
if sys.argv[1:] == ['--version']:
    print('2.1.170 (Claude Code)')
    raise SystemExit(0)
print(json.dumps({'is_error': False, 'result': 'MCP_RUN_OK', 'session_id': 'sess-mcp'}))
""",
        encoding="utf-8",
    )
    path.chmod(0o755)


def test_runner_generates_policy_mcp_config_and_curated_inputs(tmp_path: Path) -> None:
    fake = tmp_path / "claude"
    write_fake_claude(fake)
    brief = tmp_path / "brief.md"
    contract = tmp_path / "contract.md"
    packet = tmp_path / "packet.md"
    out = tmp_path / "runs" / "mcp-run"
    brief.write_text("Use the MCP context only.\n", encoding="utf-8")
    contract.write_text("Strict MCP smoke.\n", encoding="utf-8")
    packet.write_text("curated context\n", encoding="utf-8")

    result = ClaudeCodeRunner().run(
        RunConfig(
            tier="T1",
            effort="high",
            brief_path=brief,
            contract_path=contract,
            out_dir=out,
            claude_bin=str(fake),
            timeout_seconds=30,
            use_mcp=True,
            input_artifacts=(packet,),
        )
    )

    assert result.status == "succeeded"
    policy = json.loads((out / "policy.json").read_text(encoding="utf-8"))
    mcp_config = json.loads((out / "mcp-config.json").read_text(encoding="utf-8"))
    metadata = json.loads((out / "metadata.json").read_text(encoding="utf-8"))
    command = json.loads((out / "command.json").read_text(encoding="utf-8"))

    assert (out / "input_artifacts" / "packet.md").read_text(encoding="utf-8") == "curated context\n"
    assert policy["tier"] == "T1"
    assert "read_input_artifact" in policy["allowed_tools"]
    assert "HERMES_RUN_TOKEN" in mcp_config["mcpServers"]["hermes_run"]["env"]
    assert mcp_config["mcpServers"]["hermes_run"]["env"]["HERMES_RUN_POLICY"] == str(out / "policy.json")
    assert metadata["policy_sha256"]
    assert metadata["mcp_config_path"] == str(out / "mcp-config.json")
    assert metadata["strict_mcp_config"] is True
    assert "--mcp-config" in command["argv_redacted"]
    assert "--strict-mcp-config" in command["argv_redacted"]
    assert "--tools" not in command["argv_redacted"]
    assert "mcp__hermes_run__read_input_artifact" in ",".join(command["argv_redacted"])
    assert "Use the MCP context" not in json.dumps(command)
    assert mcp_config["mcpServers"]["hermes_run"]["env"]["HERMES_RUN_TOKEN"] not in json.dumps(command)
