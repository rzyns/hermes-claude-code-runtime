from __future__ import annotations

from pathlib import Path
import sys

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN_ROOT))

import pytest

from claude_code_runtime.policy import build_run_policy, write_run_policy
from claude_code_runtime.server import HermesRunServer, ToolError


def make_server(tmp_path: Path) -> HermesRunServer:
    run_root = tmp_path / "schema-run"
    input_root = run_root / "input_artifacts"
    output_root = run_root / "artifacts"
    input_root.mkdir(parents=True)
    output_root.mkdir()
    policy = build_run_policy(
        run_id="schema-run",
        run_root=run_root,
        tier="T1",
        token="token",
        input_roots=[input_root],
        output_root=output_root,
    )
    policy_path = write_run_policy(run_root / "policy.json", policy)
    return HermesRunServer(policy_path=policy_path, run_token="token")


def test_tool_specs_expose_specific_required_input_shapes(tmp_path: Path) -> None:
    server = make_server(tmp_path)
    specs = {tool["name"]: tool["inputSchema"] for tool in server.tool_specs()}

    assert specs["emit_event"]["required"] == ["kind", "message"]
    assert set(specs["emit_event"]["properties"]) >= {"kind", "message", "data"}
    assert specs["submit_artifact"]["required"] == ["name", "content"]
    assert set(specs["submit_artifact"]["properties"]) >= {"name", "kind", "content", "metadata"}
    assert specs["read_input_artifact"]["required"] == ["path"]


def test_submit_artifact_rejects_missing_name_instead_of_defaulting_to_generic_path(tmp_path: Path) -> None:
    server = make_server(tmp_path)

    with pytest.raises(ToolError) as excinfo:
        server.call_tool("submit_artifact", {"content": "missing name"})

    assert excinfo.value.failure_reason == "mcp_tool_denied"
