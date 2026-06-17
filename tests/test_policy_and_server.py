from __future__ import annotations

import json
from pathlib import Path
import sys

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN_ROOT))

from claude_code_runtime.policy import build_run_policy, verify_token, write_mcp_config, write_run_policy
from claude_code_runtime.server import HermesRunServer, ToolError


def test_policy_generation_hashes_token_and_writes_plugin_mcp_config(tmp_path: Path) -> None:
    run_root = tmp_path / "runs" / "policy-run"
    input_root = run_root / "input_artifacts"
    output_root = run_root / "artifacts"
    input_root.mkdir(parents=True)
    output_root.mkdir()

    policy = build_run_policy(
        run_id="policy-run",
        run_root=run_root,
        tier="T1",
        token="super-secret-token-value",
        input_roots=[input_root],
        output_root=output_root,
        max_read_bytes=4096,
        max_artifact_bytes=8192,
    )
    policy_path = write_run_policy(run_root / "policy.json", policy)
    mcp_config_path = write_mcp_config(
        run_root / "mcp-config.json",
        server_name="hermes_run",
        module="claude_code_runtime.server",
        env={
            "HERMES_RUN_ID": "policy-run",
            "HERMES_RUN_ROOT": str(run_root),
            "HERMES_RUN_TOKEN": "super-secret-token-value",
            "HERMES_RUN_TIER": "T1",
            "HERMES_RUN_POLICY": str(policy_path),
        },
    )

    serialized_policy = policy_path.read_text(encoding="utf-8")
    assert "super-secret-token-value" not in serialized_policy
    assert verify_token(policy, "super-secret-token-value") is True

    config = json.loads(mcp_config_path.read_text(encoding="utf-8"))
    assert config["mcpServers"]["hermes_run"]["args"] == ["-m", "claude_code_runtime.server"]
    assert config["mcpServers"]["hermes_run"]["env"]["HERMES_RUN_POLICY"] == str(policy_path)


def test_server_tools_append_redact_and_confine_paths(tmp_path: Path) -> None:
    run_root = tmp_path / "runs" / "server-T1"
    input_root = run_root / "input_artifacts"
    output_root = run_root / "artifacts"
    input_root.mkdir(parents=True)
    output_root.mkdir()
    (input_root / "packet.md").write_text("line1\nline2 secret = should-redact\nline3\n", encoding="utf-8")
    policy = build_run_policy(
        run_id="server-T1",
        run_root=run_root,
        tier="T1",
        token="run-token",
        input_roots=[input_root],
        output_root=output_root,
        max_read_bytes=200,
        max_artifact_bytes=200,
    )
    policy_path = write_run_policy(run_root / "policy.json", policy)
    server = HermesRunServer(policy_path=policy_path, run_token="run-token")

    context = server.call_tool("get_run_context", {})
    assert context["run_id"] == "server-T1"
    assert "run-token" not in json.dumps(context)

    artifact = server.call_tool(
        "submit_artifact",
        {"name": "report.md", "kind": "report", "content": "api_key = should-redact", "metadata": {}},
    )
    artifact_path = run_root / artifact["path"]
    assert artifact_path.exists()
    assert "should-redact" not in artifact_path.read_text(encoding="utf-8")

    read = server.call_tool("read_input_artifact", {"path": "packet.md", "offset": 2, "limit": 1})
    assert "should-redact" not in read["content"]
    assert "[REDACTED]" in read["content"]

    with pytest.raises(ToolError) as excinfo:
        server.call_tool("read_input_artifact", {"path": "../policy.json"})
    assert excinfo.value.failure_reason == "mcp_tool_denied"
