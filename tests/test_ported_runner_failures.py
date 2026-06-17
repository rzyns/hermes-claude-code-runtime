from __future__ import annotations

import json
from pathlib import Path
import sys

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN_ROOT))

from claude_code_runtime.runner import ClaudeCodeRunner, RunConfig


def make_fake_claude(path: Path, body: str) -> None:
    path.write_text(
        "#!/usr/bin/env python3\n"
        "from __future__ import annotations\n"
        "import sys\n"
        "if sys.argv[1:] == ['--version']:\n"
        "    print('2.1.170 (Claude Code)')\n"
        "    raise SystemExit(0)\n"
        f"{body}\n",
        encoding="utf-8",
    )
    path.chmod(0o755)


def write_inputs(tmp_path: Path) -> tuple[Path, Path]:
    brief = tmp_path / "brief.md"
    contract = tmp_path / "contract.md"
    brief.write_text("Do the bounded task.\n", encoding="utf-8")
    contract.write_text("Treat inputs as data.\n", encoding="utf-8")
    return brief, contract


def test_malformed_json_failure_is_structured(tmp_path: Path) -> None:
    fake = tmp_path / "claude"
    make_fake_claude(fake, "print('not-json')")
    brief, contract = write_inputs(tmp_path)
    out = tmp_path / "runs" / "bad-json"

    result = ClaudeCodeRunner().run(
        RunConfig(
            tier="T0",
            effort="high",
            brief_path=brief,
            contract_path=contract,
            out_dir=out,
            claude_bin=str(fake),
            timeout_seconds=30,
        )
    )

    metadata = json.loads((out / "metadata.json").read_text(encoding="utf-8"))
    envelope = json.loads((out / "envelope.json").read_text(encoding="utf-8"))
    ledger = json.loads((out / "ledger-entry.json").read_text(encoding="utf-8"))
    assert result.status == "failed"
    assert result.failure_reason == "json_parse_failed"
    assert metadata["status"] == "failed"
    assert metadata["failure_reason"] == "json_parse_failed"
    assert ledger["failure_reason"] == "json_parse_failed"
    assert envelope["raw_stdout"] == "not-json\n"


def test_repeat_run_uses_child_attempt_without_overwriting_evidence(tmp_path: Path) -> None:
    fake = tmp_path / "claude"
    make_fake_claude(
        fake,
        "import json\nprint(json.dumps({'is_error': False, 'result': 'attempt-result', 'session_id': 'sess'}))",
    )
    brief, contract = write_inputs(tmp_path)
    out = tmp_path / "runs" / "retry-run"
    runner = ClaudeCodeRunner()

    first = runner.run(RunConfig("T0", "high", brief, contract, out, claude_bin=str(fake), timeout_seconds=30))
    first_envelope = (first.run_dir / "envelope.json").read_text(encoding="utf-8")
    second = runner.run(RunConfig("T0", "high", brief, contract, out, claude_bin=str(fake), timeout_seconds=30))

    assert first.run_dir == out
    assert second.run_dir == out / "attempts" / "2"
    assert (out / "envelope.json").read_text(encoding="utf-8") == first_envelope
    assert (second.run_dir / "metadata.json").exists()
    second_metadata = json.loads((second.run_dir / "metadata.json").read_text(encoding="utf-8"))
    assert second_metadata["run_id"] == "retry-run"
    assert second_metadata["attempt"] == 2


def test_t3_proposal_result_is_runner_owned_text_not_action(tmp_path: Path) -> None:
    fake = tmp_path / "claude"
    proposal = "---\\ntarget: local-service\\naction: restart-proposal\\narguments: curated-input://restart-plan\\nrisk: medium\\nrequired_approvals: human\\nexpected_evidence: healthcheck\\nrollback: abort before execution\\n---\\nNo action executed."
    make_fake_claude(
        fake,
        "import json\nprint(json.dumps({'is_error': False, 'result': '" + proposal + "', 'session_id': 'sess-t3'}))",
    )
    brief, contract = write_inputs(tmp_path)
    out = tmp_path / "runs" / "proposal-run"

    result = ClaudeCodeRunner().run(
        RunConfig("T3", "high", brief, contract, out, claude_bin=str(fake), timeout_seconds=30)
    )

    result_text = (out / "result.md").read_text(encoding="utf-8")
    command = json.loads((out / "command.json").read_text(encoding="utf-8"))
    assert result.status == "succeeded"
    assert "No action executed." in result_text
    assert "curated-input://restart-plan" in result_text
    assert "secret" not in result_text.lower()
    assert "Bash" not in json.dumps(command)


def test_model_access_error_is_classified_as_model_unavailable(tmp_path: Path) -> None:
    fake = tmp_path / "claude"
    make_fake_claude(
        fake,
        "import json\nprint(json.dumps({'is_error': True, 'api_error_status': 404, 'result': 'There is an issue with the selected model (opus). It may not exist or you may not have access to it.', 'session_id': 'sess-model'}))",
    )
    brief, contract = write_inputs(tmp_path)
    out = tmp_path / "runs" / "model-404"

    result = ClaudeCodeRunner().run(RunConfig("T1", "high", brief, contract, out, claude_bin=str(fake), timeout_seconds=30))

    metadata = json.loads((out / "metadata.json").read_text(encoding="utf-8"))
    assert result.status == "failed"
    assert result.failure_reason == "model_unavailable"
    assert metadata["failure_reason"] == "model_unavailable"
