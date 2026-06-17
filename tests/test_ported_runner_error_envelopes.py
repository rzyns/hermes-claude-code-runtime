from __future__ import annotations

import json
from pathlib import Path
import sys

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN_ROOT))

from claude_code_runtime.runner import ClaudeCodeRunner, RunConfig


def test_nonzero_json_error_envelope_is_preserved_and_not_misclassified_by_permission_denials_field(tmp_path: Path) -> None:
    fake = tmp_path / "claude"
    fake.write_text(
        """#!/usr/bin/env python3
from __future__ import annotations
import json
import sys
if sys.argv[1:] == ['--version']:
    print('2.1.170 (Claude Code)')
    raise SystemExit(0)
print(json.dumps({
    'type': 'result',
    'subtype': 'error_max_turns',
    'is_error': True,
    'session_id': 'sess-max-turns',
    'total_cost_usd': 0.01,
    'duration_ms': 44,
    'permission_denials': [],
    'terminal_reason': 'max_turns',
    'errors': ['Reached maximum number of turns (1)'],
}))
raise SystemExit(1)
""",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    brief = tmp_path / "brief.md"
    contract = tmp_path / "contract.md"
    brief.write_text("brief\n", encoding="utf-8")
    contract.write_text("contract\n", encoding="utf-8")
    out = tmp_path / "runs" / "max-turns"

    result = ClaudeCodeRunner().run(
        RunConfig("T1", "high", brief, contract, out, claude_bin=str(fake), timeout_seconds=30)
    )

    metadata = json.loads((out / "metadata.json").read_text(encoding="utf-8"))
    envelope = json.loads((out / "envelope.json").read_text(encoding="utf-8"))
    assert result.status == "failed"
    assert result.failure_reason == "unknown_cli_error"
    assert metadata["session_id"] == "sess-max-turns"
    assert metadata["total_cost_usd"] == 0.01
    assert envelope["subtype"] == "error_max_turns"
