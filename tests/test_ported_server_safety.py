from __future__ import annotations

from pathlib import Path
import sys

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN_ROOT))

import pytest

from claude_code_runtime.policy import build_run_policy, write_run_policy
from claude_code_runtime.server import HermesRunServer, ToolError


def make_policy_file(
    run_root: Path,
    *,
    tier: str = "T1",
    token: str = "token",
    lifetime: int = 3600,
    max_read_bytes: int = 64_000,
    max_artifact_bytes: int = 64_000,
) -> Path:
    input_root = run_root / "input_artifacts"
    output_root = run_root / "artifacts"
    input_root.mkdir(parents=True)
    output_root.mkdir()
    policy = build_run_policy(
        run_id=run_root.name,
        run_root=run_root,
        tier=tier,
        token=token,
        input_roots=[input_root],
        output_root=output_root,
        token_lifetime_seconds=lifetime,
        max_read_bytes=max_read_bytes,
        max_artifact_bytes=max_artifact_bytes,
    )
    return write_run_policy(run_root / "policy.json", policy)


def test_wrong_and_expired_tokens_are_denied(tmp_path: Path) -> None:
    valid_policy = make_policy_file(tmp_path / "valid", token="correct")
    with pytest.raises(ToolError) as wrong:
        HermesRunServer(policy_path=valid_policy, run_token="wrong")
    assert wrong.value.failure_reason == "mcp_tool_denied"

    expired_policy = make_policy_file(tmp_path / "expired", token="correct", lifetime=-1)
    with pytest.raises(ToolError) as expired:
        HermesRunServer(policy_path=expired_policy, run_token="correct")
    assert expired.value.failure_reason == "mcp_tool_denied"


def test_read_rejects_symlink_escape_and_oversized_input(tmp_path: Path) -> None:
    run_root = tmp_path / "safe"
    policy_path = make_policy_file(run_root, token="token", max_read_bytes=5)
    inside = run_root / "input_artifacts"
    outside = tmp_path / "outside-secret.txt"
    outside.write_text("outside", encoding="utf-8")
    (inside / "escape.md").symlink_to(outside)
    (inside / "too-big.md").write_text("123456", encoding="utf-8")
    server = HermesRunServer(policy_path=policy_path, run_token="token")

    with pytest.raises(ToolError) as escaped:
        server.call_tool("read_input_artifact", {"path": "escape.md"})
    assert escaped.value.failure_reason == "mcp_tool_denied"

    with pytest.raises(ToolError) as too_big:
        server.call_tool("read_input_artifact", {"path": "too-big.md"})
    assert too_big.value.failure_reason == "mcp_tool_denied"


def test_submit_artifact_versions_duplicates_and_enforces_size_cap(tmp_path: Path) -> None:
    run_root = tmp_path / "artifact-run"
    policy_path = make_policy_file(run_root, token="token", max_artifact_bytes=10)
    server = HermesRunServer(policy_path=policy_path, run_token="token")

    first = server.call_tool("submit_artifact", {"name": "report.md", "content": "one"})
    second = server.call_tool("submit_artifact", {"name": "report.md", "content": "two"})
    assert first["path"] == "artifacts/report.md"
    assert second["path"] == "artifacts/report.2.md"
    assert (run_root / first["path"]).read_text(encoding="utf-8") == "one"
    assert (run_root / second["path"]).read_text(encoding="utf-8") == "two"

    with pytest.raises(ToolError) as too_large:
        server.call_tool("submit_artifact", {"name": "large.md", "content": "x" * 11})
    assert too_large.value.failure_reason == "mcp_tool_denied"
