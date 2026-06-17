from __future__ import annotations

import json
from pathlib import Path
import sys

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN_ROOT))

import pytest

from claude_code_runtime.policy import build_run_policy, write_run_policy
from claude_code_runtime.runner import ClaudeCodeRunner, RunConfig
from claude_code_runtime.server import HermesRunServer, ToolError, is_sensitive_key, redact_text


def write_policy(
    run_root: Path,
    *,
    token: str = "token",
    tier: str = "T1",
    input_root: Path | None = None,
    output_root: Path | None = None,
    max_read_lines: int = 2000,
) -> Path:
    input_root = input_root or (run_root / "input_artifacts")
    output_root = output_root or (run_root / "artifacts")
    input_root.mkdir(parents=True, exist_ok=True)
    output_root.mkdir(parents=True, exist_ok=True)
    policy = build_run_policy(
        run_id=run_root.name,
        run_root=run_root,
        tier=tier,
        token=token,
        input_roots=[input_root],
        output_root=output_root,
        max_read_lines=max_read_lines,
    )
    return write_run_policy(run_root / "policy.json", policy)


def test_from_env_rejects_policy_inconsistent_run_identity(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    run_root = tmp_path / "env-run"
    policy_path = write_policy(run_root, token="token", tier="T1")
    monkeypatch.setenv("HERMES_RUN_POLICY", str(policy_path))
    monkeypatch.setenv("HERMES_RUN_TOKEN", "token")
    monkeypatch.setenv("HERMES_RUN_ID", "wrong-run")
    monkeypatch.setenv("HERMES_RUN_ROOT", str(run_root))
    monkeypatch.setenv("HERMES_RUN_TIER", "T1")

    with pytest.raises(ToolError) as excinfo:
        HermesRunServer.from_env()

    assert excinfo.value.failure_reason == "mcp_unavailable"


def test_server_rejects_policy_roots_outside_run_root(tmp_path: Path) -> None:
    run_root = tmp_path / "root-run"
    outside_input = tmp_path / "outside-input"
    outside_output = tmp_path / "outside-output"
    outside_input.mkdir()
    outside_output.mkdir()

    outside_input_policy = write_policy(run_root, input_root=outside_input, output_root=run_root / "artifacts")
    with pytest.raises(ToolError) as input_exc:
        HermesRunServer(policy_path=outside_input_policy, run_token="token")
    assert input_exc.value.failure_reason == "mcp_unavailable"

    # Rewrite after the first rejected policy because write_policy uses the same path.
    outside_output_policy = write_policy(run_root, input_root=run_root / "input_artifacts", output_root=outside_output)
    with pytest.raises(ToolError) as output_exc:
        HermesRunServer(policy_path=outside_output_policy, run_token="token")
    assert output_exc.value.failure_reason == "mcp_unavailable"


def test_call_time_input_root_symlink_swap_is_denied(tmp_path: Path) -> None:
    run_root = tmp_path / "input-root-swap-run"
    policy_path = write_policy(run_root)
    server = HermesRunServer(policy_path=policy_path, run_token="token")
    outside_input = tmp_path / "outside-input-after-startup"
    outside_input.mkdir()
    (outside_input / "secret.txt").write_text("OUTSIDE_SECRET", encoding="utf-8")
    input_root = run_root / "input_artifacts"
    input_root.rmdir()
    input_root.symlink_to(outside_input, target_is_directory=True)

    with pytest.raises(ToolError) as list_exc:
        server.call_tool("list_input_artifacts", {})
    assert list_exc.value.failure_reason == "mcp_tool_denied"

    with pytest.raises(ToolError) as read_exc:
        server.call_tool("read_input_artifact", {"path": "secret.txt"})
    assert read_exc.value.failure_reason == "mcp_tool_denied"

    events = (run_root / "events.ndjson").read_text(encoding="utf-8")
    assert events.count("input root escaped run root") >= 2


def test_call_time_output_root_symlink_swap_is_denied(tmp_path: Path) -> None:
    run_root = tmp_path / "output-root-swap-run"
    policy_path = write_policy(run_root)
    server = HermesRunServer(policy_path=policy_path, run_token="token")
    outside_output = tmp_path / "outside-output-after-startup"
    outside_output.mkdir()
    output_root = run_root / "artifacts"
    output_root.rmdir()
    output_root.symlink_to(outside_output, target_is_directory=True)

    with pytest.raises(ToolError) as submit_exc:
        server.call_tool("submit_artifact", {"name": "leak.txt", "content": "hello"})
    assert submit_exc.value.failure_reason == "mcp_tool_denied"
    assert not (outside_output / "leak.txt").exists()

    events = (run_root / "events.ndjson").read_text(encoding="utf-8")
    assert "output root escaped run root" in events


def test_submit_artifact_rejects_dot_directory_and_binary_content(tmp_path: Path) -> None:
    run_root = tmp_path / "artifact-hardening"
    policy_path = write_policy(run_root)
    server = HermesRunServer(policy_path=policy_path, run_token="token")

    with pytest.raises(ToolError) as dot_exc:
        server.call_tool("submit_artifact", {"name": ".", "content": "x"})
    assert dot_exc.value.failure_reason == "mcp_tool_denied"

    with pytest.raises(ToolError) as binary_exc:
        server.call_tool("submit_artifact", {"name": "binary.md", "content": "abc\x00def"})
    assert binary_exc.value.failure_reason == "mcp_tool_denied"


def test_submit_artifact_rejects_versioned_symlink_escape(tmp_path: Path) -> None:
    run_root = tmp_path / "artifact-version-symlink"
    policy_path = write_policy(run_root)
    server = HermesRunServer(policy_path=policy_path, run_token="token")
    outside = tmp_path / "outside" / "owned.txt"
    outside.parent.mkdir()

    first = server.call_tool("submit_artifact", {"name": "report.md", "content": "first"})
    assert first["path"] == "artifacts/report.md"
    (run_root / "artifacts" / "report.2.md").symlink_to(outside)

    with pytest.raises(ToolError) as excinfo:
        server.call_tool("submit_artifact", {"name": "report.md", "content": "second"})

    assert excinfo.value.failure_reason == "mcp_tool_denied"
    assert not outside.exists()
    events = (run_root / "events.ndjson").read_text(encoding="utf-8")
    assert "artifact unsafe existing target rejected" in events


def test_submit_artifact_rejects_nested_path_under_existing_file_deterministically(tmp_path: Path) -> None:
    from claude_code_runtime.server import handle_jsonrpc

    run_root = tmp_path / "artifact-parent-file"
    policy_path = write_policy(run_root)
    server = HermesRunServer(policy_path=policy_path, run_token="token")
    first = server.call_tool("submit_artifact", {"name": "foo", "content": "first"})
    assert first["path"] == "artifacts/foo"

    with pytest.raises(ToolError) as excinfo:
        server.call_tool("submit_artifact", {"name": "foo/bar.txt", "content": "second"})
    assert excinfo.value.failure_reason == "mcp_tool_denied"

    response = handle_jsonrpc(
        server,
        {
            "jsonrpc": "2.0",
            "id": 43,
            "method": "tools/call",
            "params": {"name": "submit_artifact", "arguments": {"name": "foo/bar.txt", "content": "third"}},
        },
    )
    assert response is not None
    assert response["id"] == 43
    assert response["error"]["code"] == -32000
    assert response["error"]["data"]["failure_reason"] == "mcp_tool_denied"

    events = (run_root / "events.ndjson").read_text(encoding="utf-8")
    assert events.count("artifact parent path is not a directory") >= 2


def test_redaction_covers_token_cookie_oauth_and_session_assignments(tmp_path: Path) -> None:
    run_root = tmp_path / "redaction-run"
    policy_path = write_policy(run_root)
    input_file = run_root / "input_artifacts" / "packet.md"
    input_file.write_text(
        "token = abcdef1234567890abcdef\n"
        "oauth_access_token = oauthsecret1234567890\n"
        "Cookie: sid=sessionsecret1234567890\n"
        "session_id = sessionsecret1234567890\n",
        encoding="utf-8",
    )
    server = HermesRunServer(policy_path=policy_path, run_token="token")

    server.call_tool("emit_event", {"kind": "note", "message": "token = abcdef1234567890abcdef", "data": {"cookie": "Cookie: sid=sessionsecret1234567890"}})
    artifact = server.call_tool("submit_artifact", {"name": "redacted.md", "content": "oauth_access_token = oauthsecret1234567890"})
    read = server.call_tool("read_input_artifact", {"path": "packet.md"})

    combined = (
        (run_root / "events.ndjson").read_text(encoding="utf-8")
        + (run_root / artifact["path"]).read_text(encoding="utf-8")
        + read["content"]
    )
    for raw in ["abcdef1234567890abcdef", "oauthsecret1234567890", "sessionsecret1234567890"]:
        assert raw not in combined
    assert "[REDACTED]" in combined


def test_read_input_artifact_clamps_caller_limit_to_policy_max_read_lines(tmp_path: Path) -> None:
    run_root = tmp_path / "line-cap-run"
    policy_path = write_policy(run_root, max_read_lines=1)
    packet = run_root / "input_artifacts" / "packet.md"
    packet.write_text("line1\nline2\nline3\n", encoding="utf-8")
    server = HermesRunServer(policy_path=policy_path, run_token="token")

    result = server.call_tool("read_input_artifact", {"path": "packet.md", "offset": 1, "limit": 99})

    assert result["limit"] == 1
    assert result["content"] == "line1\n"


def test_mcp_failure_reasons_are_classified_from_json_envelopes(tmp_path: Path) -> None:
    fake = tmp_path / "claude"
    fake.write_text(
        """#!/usr/bin/env python3
from __future__ import annotations
import json
import sys
if sys.argv[1:] == ['--version']:
    print('2.1.170 (Claude Code)')
    raise SystemExit(0)
print(json.dumps({'is_error': True, 'failure_reason': 'mcp_tool_denied', 'result': 'mcp_tool_denied'}))
""",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    brief = tmp_path / "brief.md"
    contract = tmp_path / "contract.md"
    brief.write_text("brief\n", encoding="utf-8")
    contract.write_text("contract\n", encoding="utf-8")

    result = ClaudeCodeRunner().run(RunConfig("T1", "high", brief, contract, tmp_path / "run", claude_bin=str(fake)))

    assert result.status == "failed"
    assert result.failure_reason == "mcp_tool_denied"


def test_internal_tool_denials_are_logged(tmp_path: Path) -> None:
    run_root = tmp_path / "denial-log-run"
    policy_path = write_policy(run_root)
    server = HermesRunServer(policy_path=policy_path, run_token="token")

    with pytest.raises(ToolError):
        server.call_tool("emit_event", {"kind": "bad", "message": "bad kind"})
    with pytest.raises(ToolError):
        server.call_tool("submit_artifact", {"content": "missing name"})

    events = (run_root / "events.ndjson").read_text(encoding="utf-8")
    assert events.count("mcp_tool_denied") >= 2
    assert "unknown event kind" in events
    assert "malformed tool arguments" in events


def test_server_rejects_tier_policy_broadening(tmp_path: Path) -> None:
    run_root = tmp_path / "tier-broadening-run"
    policy_path = write_policy(run_root, token="token", tier="T0")
    policy = json.loads(policy_path.read_text(encoding="utf-8"))
    policy["allowed_tools"].append("read_input_artifact")
    policy_path.write_text(json.dumps(policy), encoding="utf-8")

    with pytest.raises(ToolError) as excinfo:
        HermesRunServer(policy_path=policy_path, run_token="token")

    assert excinfo.value.failure_reason == "mcp_unavailable"


def test_structured_secret_redaction_covers_json_keys_and_text_forms(tmp_path: Path) -> None:
    run_root = tmp_path / "structured-redaction-run"
    policy_path = write_policy(run_root)
    input_file = run_root / "input_artifacts" / "structured.json"
    input_file.write_text(
        '{"token":"json-token-1234567890","session_id":"json-session-1234567890","nested":{"cookie":"json-cookie-1234567890"}}\n',
        encoding="utf-8",
    )
    server = HermesRunServer(policy_path=policy_path, run_token="token")

    server.call_tool(
        "emit_event",
        {
            "kind": "note",
            "message": '{"oauth_access_token":"event-oauth-1234567890"}',
            "data": {"token": "event-token-1234567890", "nested": {"cookie": "event-cookie-1234567890"}},
        },
    )
    artifact = server.call_tool(
        "submit_artifact",
        {
            "name": "structured.md",
            "content": '{"token":"artifact-token-1234567890","cookie":"artifact-cookie-1234567890"}',
        },
    )
    read = server.call_tool("read_input_artifact", {"path": "structured.json"})

    combined = (
        (run_root / "events.ndjson").read_text(encoding="utf-8")
        + (run_root / artifact["path"]).read_text(encoding="utf-8")
        + read["content"]
    )
    for raw in [
        "json-token-1234567890",
        "json-session-1234567890",
        "json-cookie-1234567890",
        "event-oauth-1234567890",
        "event-token-1234567890",
        "event-cookie-1234567890",
        "artifact-token-1234567890",
        "artifact-cookie-1234567890",
    ]:
        assert raw not in combined
    assert "[REDACTED]" in combined


def test_read_input_artifact_rejects_nul_bytes(tmp_path: Path) -> None:
    run_root = tmp_path / "nul-read-run"
    policy_path = write_policy(run_root)
    packet = run_root / "input_artifacts" / "packet.txt"
    packet.write_bytes(b"ok\x00not-ok")
    server = HermesRunServer(policy_path=policy_path, run_token="token")

    with pytest.raises(ToolError) as excinfo:
        server.call_tool("read_input_artifact", {"path": "packet.txt"})

    assert excinfo.value.failure_reason == "mcp_tool_denied"
    assert "binary input artifact rejected" in (run_root / "events.ndjson").read_text(encoding="utf-8")


def test_malformed_jsonrpc_tool_arguments_are_deterministic_and_logged(tmp_path: Path) -> None:
    from claude_code_runtime.server import handle_jsonrpc

    run_root = tmp_path / "malformed-args-run"
    policy_path = write_policy(run_root)
    server = HermesRunServer(policy_path=policy_path, run_token="token")

    response = handle_jsonrpc(
        server,
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "emit_event", "arguments": "not-an-object"}},
    )

    assert response is not None
    assert response["error"]["data"]["failure_reason"] == "mcp_tool_denied"
    events = (run_root / "events.ndjson").read_text(encoding="utf-8")
    assert "malformed tool arguments" in events


def test_path_like_tool_arguments_reject_nul_deterministically(tmp_path: Path) -> None:
    from claude_code_runtime.server import handle_jsonrpc

    run_root = tmp_path / "nul-argument-run"
    policy_path = write_policy(run_root)
    server = HermesRunServer(policy_path=policy_path, run_token="token")

    for tool, arguments in [
        ("submit_artifact", {"name": "bad\x00name", "content": "safe"}),
        ("read_input_artifact", {"path": "bad\x00path"}),
    ]:
        with pytest.raises(ToolError) as excinfo:
            server.call_tool(tool, arguments)
        assert excinfo.value.failure_reason == "mcp_tool_denied"

    for request_id, tool, arguments in [
        (41, "submit_artifact", {"name": "bad\x00name", "content": "safe"}),
        (42, "read_input_artifact", {"path": "bad\x00path"}),
    ]:
        response = handle_jsonrpc(
            server,
            {"jsonrpc": "2.0", "id": request_id, "method": "tools/call", "params": {"name": tool, "arguments": arguments}},
        )
        assert response is not None
        assert response["id"] == request_id
        assert response["error"]["code"] == -32000
        assert response["error"]["data"]["failure_reason"] == "mcp_tool_denied"

    events = (run_root / "events.ndjson").read_text(encoding="utf-8")
    assert events.count("malformed tool arguments") >= 4
    assert "must not contain NUL" in events


def test_final_review_sensitive_key_variants_are_redacted(tmp_path: Path) -> None:
    run_root = tmp_path / "final-redaction-run"
    policy_path = write_policy(run_root)
    server = HermesRunServer(policy_path=policy_path, run_token="token")
    sensitive_data = {
        "HERMES_" + "RUN_TOKEN": "hermes-" + "token-1234567890",
        "github_token": "github-" + "token-1234567890",
        "refreshToken": "refresh-" + "token-1234567890",
        "x_api_key": "api-" + "key-1234567890",
        "auth_token": "auth-" + "token-1234567890",
    }
    denial_token = "denial-" + "token-1234567890"

    server.call_tool(
        "emit_event",
        {
            "kind": "note",
            "message": "sensitive variants",
            "data": sensitive_data,
        },
    )
    with pytest.raises(ToolError):
        server.call_tool(
            "submit_artifact",
            {"content": "missing name", "github_token": denial_token},
        )

    events = (run_root / "events.ndjson").read_text(encoding="utf-8")
    for raw in [*sensitive_data.values(), denial_token]:
        assert raw not in events
    assert events.count("[REDACTED]") >= 6


def test_read_input_artifact_rejects_dot_and_directories_with_denial_event(tmp_path: Path) -> None:
    run_root = tmp_path / "directory-read-run"
    policy_path = write_policy(run_root)
    subdir = run_root / "input_artifacts" / "subdir"
    subdir.mkdir()
    server = HermesRunServer(policy_path=policy_path, run_token="token")

    for rel_path in [".", "subdir"]:
        with pytest.raises(ToolError) as excinfo:
            server.call_tool("read_input_artifact", {"path": rel_path})
        assert excinfo.value.failure_reason == "mcp_tool_denied"

    events = (run_root / "events.ndjson").read_text(encoding="utf-8")
    assert events.count("input path is not a file") >= 2


def test_falsey_non_object_jsonrpc_params_and_arguments_are_rejected(tmp_path: Path) -> None:
    from claude_code_runtime.server import handle_jsonrpc

    run_root = tmp_path / "falsey-jsonrpc-run"
    policy_path = write_policy(run_root)
    server = HermesRunServer(policy_path=policy_path, run_token="token")

    for bad_params in [[], None]:
        params_response = handle_jsonrpc(server, {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": bad_params})
        assert params_response is not None
        assert params_response["error"]["code"] == -32602
        assert params_response["error"]["data"]["failure_reason"] == "mcp_tool_denied"

    for bad_arguments in [[], "", False, None]:
        response = handle_jsonrpc(
            server,
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "get_run_context", "arguments": bad_arguments}},
        )
        assert response is not None
        assert response["error"]["code"] == -32602
        assert response["error"]["data"]["failure_reason"] == "mcp_tool_denied"

    events = (run_root / "events.ndjson").read_text(encoding="utf-8")
    assert events.count("malformed tools/call params") >= 2
    assert events.count("malformed tool arguments") >= 4


def test_read_input_artifact_rejects_malformed_offset_and_limit(tmp_path: Path) -> None:
    run_root = tmp_path / "malformed-read-args-run"
    policy_path = write_policy(run_root)
    packet = run_root / "input_artifacts" / "packet.md"
    packet.write_text("line1\nline2\n", encoding="utf-8")
    server = HermesRunServer(policy_path=policy_path, run_token="token")

    bad_values = [
        {"path": "packet.md", "offset": "bad"},
        {"path": "packet.md", "limit": "bad"},
        {"path": "packet.md", "offset": 0},
        {"path": "packet.md", "limit": 0},
        {"path": "packet.md", "offset": False},
        {"path": "packet.md", "limit": False},
        {"path": "packet.md", "offset": 1.9},
        {"path": "packet.md", "limit": 1.9},
    ]
    for arguments in bad_values:
        with pytest.raises(ToolError) as excinfo:
            server.call_tool("read_input_artifact", arguments)
        assert excinfo.value.failure_reason == "mcp_tool_denied"

    events = (run_root / "events.ndjson").read_text(encoding="utf-8")
    assert events.count("malformed tool arguments") >= len(bad_values)


def test_runner_classifies_mcp_failure_reason_from_stderr_when_stdout_is_not_json(tmp_path: Path) -> None:
    fake = tmp_path / "claude"
    fake.write_text(
        """#!/usr/bin/env python3
from __future__ import annotations
import sys
if sys.argv[1:] == ['--version']:
    print('2.1.170 (Claude Code)')
    raise SystemExit(0)
sys.stdout.write('not-json')
sys.stderr.write('mcp_unavailable: server unavailable\\n')
raise SystemExit(7)
""",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    brief = tmp_path / "brief.md"
    contract = tmp_path / "contract.md"
    brief.write_text("brief\n", encoding="utf-8")
    contract.write_text("contract\n", encoding="utf-8")

    result = ClaudeCodeRunner().run(RunConfig("T1", "high", brief, contract, tmp_path / "run", claude_bin=str(fake)))

    assert result.status == "failed"
    assert result.failure_reason == "mcp_unavailable"


def test_authorization_and_private_key_redaction_do_not_leak_tails() -> None:
    bearer_secret = "secretbearertail1234567890"
    basic_secret = "basiccredentialtail1234567890"
    private_secret = "privatekeytail1234567890"

    redacted = redact_text(
        f"Authorization: Bearer {bearer_secret}\n"
        f"Authorization: Basic {basic_secret}\n"
        f"Authorization : Basic {basic_secret}\n"
        f"Authorization = Basic {basic_secret}\n"
        f"private_key = {private_secret}\n"
    )

    assert bearer_secret not in redacted
    assert basic_secret not in redacted
    assert private_secret not in redacted
    assert is_sensitive_key("private_key") is True
    assert is_sensitive_key("privateKey") is True
    assert is_sensitive_key("key_material") is True


def test_runner_uses_minimal_env_without_ambient_synthetic_secret(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("HERMES_REVIEW_SYNTHETIC_SECRET", "ambient-secret-1234567890")
    fake = tmp_path / "claude"
    fake.write_text(
        """#!/usr/bin/env python3
from __future__ import annotations
import json
import os
import sys
if sys.argv[1:] == ['--version']:
    print('2.1.170 (Claude Code)')
    raise SystemExit(0)
print(json.dumps({
    'type': 'result',
    'subtype': 'success',
    'session_id': 'minimal-env-session',
    'num_turns': 1,
    'total_cost_usd': 0.0,
    'duration_ms': 1,
    'result': 'synthetic_secret_visible_to_child=' + str('HERMES_REVIEW_SYNTHETIC_SECRET' in os.environ),
}))
""",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    brief = tmp_path / "brief.md"
    contract = tmp_path / "contract.md"
    brief.write_text("brief\n", encoding="utf-8")
    contract.write_text("contract\n", encoding="utf-8")

    result = ClaudeCodeRunner().run(RunConfig("T1", "high", brief, contract, tmp_path / "run", claude_bin=str(fake)))

    assert result.status == "succeeded"
    assert "synthetic_secret_visible_to_child=False" in (result.run_dir / "result.md").read_text(encoding="utf-8")
    command = json.loads((result.run_dir / "command.json").read_text(encoding="utf-8"))
    assert command["env_policy"] == "minimal"
    assert "HERMES_REVIEW_SYNTHETIC_SECRET" not in command.get("env_allowlist", [])


def test_runner_rejects_native_or_broadened_tool_overrides(tmp_path: Path) -> None:
    fake = tmp_path / "claude"
    fake.write_text("#!/usr/bin/env python3\nraise SystemExit(0)\n", encoding="utf-8")
    fake.chmod(0o755)
    brief = tmp_path / "brief.md"
    contract = tmp_path / "contract.md"
    brief.write_text("brief\n", encoding="utf-8")
    contract.write_text("contract\n", encoding="utf-8")
    runner = ClaudeCodeRunner()

    with pytest.raises(ValueError):
        runner.run(RunConfig("T1", "high", brief, contract, tmp_path / "native-tools", claude_bin=str(fake), use_mcp=True, tools="Bash,Read"))

    with pytest.raises(ValueError):
        runner.run(RunConfig("T1", "high", brief, contract, tmp_path / "native-allowed", claude_bin=str(fake), use_mcp=True, allowed_tools=("Bash",)))

    with pytest.raises(ValueError):
        runner.run(
            RunConfig(
                "T0",
                "high",
                brief,
                contract,
                tmp_path / "tier-broadened",
                claude_bin=str(fake),
                use_mcp=True,
                allowed_tools=("mcp__hermes_run__read_input_artifact",),
            )
        )

    with pytest.raises(ValueError):
        runner.run(
            RunConfig(
                "T1",
                "high",
                brief,
                contract,
                tmp_path / "server-name-comma",
                claude_bin=str(fake),
                use_mcp=True,
                mcp_server_name="x,Bash,Read",
            )
        )


def test_tool_schema_rejects_null_and_wrong_typed_arguments(tmp_path: Path) -> None:
    run_root = tmp_path / "schema-validation-run"
    policy_path = write_policy(run_root)
    server = HermesRunServer(policy_path=policy_path, run_token="token")

    bad_calls = [
        ("submit_artifact", {"name": "null.md", "content": None}),
        ("submit_artifact", {"name": "meta.md", "content": "ok", "metadata": None}),
        ("emit_event", {"kind": "note", "message": None}),
        ("emit_event", {"kind": "note", "message": "ok", "data": None}),
        ("read_input_artifact", {"path": None}),
        ("read_input_artifact", {"path": "packet.md", "offset": "1"}),
        ("get_run_context", {"unexpected": "x"}),
    ]
    for tool_name, arguments in bad_calls:
        with pytest.raises(ToolError) as excinfo:
            server.call_tool(tool_name, arguments)
        assert excinfo.value.failure_reason == "mcp_tool_denied"

    events = (run_root / "events.ndjson").read_text(encoding="utf-8")
    assert events.count("malformed tool arguments") >= len(bad_calls)
