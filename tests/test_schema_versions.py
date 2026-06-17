from __future__ import annotations

import json
from pathlib import Path
import sys

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN_ROOT))

from claude_code_runtime import policy, runner
from claude_code_runtime.policy import build_run_policy, write_run_policy
from claude_code_runtime.server import HermesRunServer, ToolError


def test_ported_schema_versions_use_claude_code_runtime_names(tmp_path: Path) -> None:
    assert policy.REDACTION_PATTERNS_VERSION == "claude-code-runtime-redaction.v1"
    assert runner.REDACTION_PATTERNS_VERSION == "claude-code-runtime-redaction.v1"

    run_root = tmp_path / "runs" / "schema-run"
    input_root = run_root / "input_artifacts"
    output_root = run_root / "artifacts"
    input_root.mkdir(parents=True)
    output_root.mkdir()
    policy_path = write_run_policy(
        run_root / "policy.json",
        build_run_policy(
            run_id="schema-run",
            run_root=run_root,
            tier="T1",
            token="run-token",
            input_roots=[input_root],
            output_root=output_root,
        ),
    )
    server = HermesRunServer(policy_path=policy_path, run_token="run-token")

    server.call_tool("emit_event", {"kind": "note", "message": "schema smoke"})
    server.call_tool("submit_artifact", {"name": "schema.md", "content": "schema smoke"})
    try:
        server.call_tool("does_not_exist", {})
    except ToolError:
        pass

    events = [json.loads(line) for line in (run_root / "events.ndjson").read_text(encoding="utf-8").splitlines()]
    assert {event["schema_version"] for event in events} == {"claude-code-runtime-event.v1"}
