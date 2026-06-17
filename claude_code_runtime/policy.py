from __future__ import annotations

import hashlib
import hmac
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Iterable

REDACTION_PATTERNS_VERSION = "claude-code-runtime-redaction.v1"
POLICY_SCHEMA_VERSION = "claude-code-runtime-policy.v1"

MINIMAL_TOOLS = [
    "get_run_context",
    "emit_event",
    "submit_artifact",
    "list_input_artifacts",
    "read_input_artifact",
]
T0_TOOLS = ["get_run_context", "emit_event", "submit_artifact"]

APPROVAL_DEFAULTS = {
    "T0": "none",
    "T1": "none",
    "T2": "verification-required",
    "T3": "proposal-only",
}


def utc_now() -> datetime:
    return datetime.now(UTC)


def utc_iso(dt: datetime) -> str:
    return dt.astimezone(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def allowed_tools_for_tier(tier: str) -> list[str]:
    if tier == "T0":
        return list(T0_TOOLS)
    if tier in {"T1", "T2", "T3"}:
        return list(MINIMAL_TOOLS)
    raise ValueError(f"unknown tier: {tier}")


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def build_run_policy(
    *,
    run_id: str,
    run_root: Path,
    tier: str,
    token: str,
    input_roots: Iterable[Path],
    output_root: Path,
    max_read_bytes: int = 64_000,
    max_read_lines: int = 2_000,
    max_artifact_bytes: int = 64_000,
    token_lifetime_seconds: int = 3600,
) -> dict[str, Any]:
    run_root = run_root.resolve()
    output_root = output_root.resolve()
    input_root_values = [str(Path(root).resolve()) for root in input_roots]
    expires_at = utc_now() + timedelta(seconds=token_lifetime_seconds)
    return {
        "schema_version": POLICY_SCHEMA_VERSION,
        "policy_version": POLICY_SCHEMA_VERSION,
        "run_id": run_id,
        "run_root": str(run_root),
        "tier": tier,
        "allowed_tools": allowed_tools_for_tier(tier),
        "allowed_input_roots": input_root_values,
        "allowed_output_root": str(output_root),
        "max_read_bytes": max_read_bytes,
        "max_read_lines": max_read_lines,
        "max_artifact_bytes": max_artifact_bytes,
        "redaction_patterns_version": REDACTION_PATTERNS_VERSION,
        "token": {
            "hash_algorithm": "sha256",
            "hash": sha256_text(token),
            "expires_at": utc_iso(expires_at),
        },
        "approval_policy": APPROVAL_DEFAULTS[tier],
    }


def verify_token(policy: dict[str, Any], token: str, *, now: datetime | None = None) -> bool:
    token_meta = policy.get("token") or {}
    if token_meta.get("hash_algorithm") != "sha256":
        return False
    expected = str(token_meta.get("hash") or "")
    actual = sha256_text(token)
    if not hmac.compare_digest(expected, actual):
        return False
    expires_at = token_meta.get("expires_at")
    if expires_at:
        try:
            expiry = datetime.fromisoformat(str(expires_at).replace("Z", "+00:00"))
        except ValueError:
            return False
        if (now or utc_now()) >= expiry:
            return False
    return True


def write_run_policy(path: Path, policy: dict[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(policy, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def write_mcp_config(
    path: Path,
    *,
    server_name: str,
    module: str,
    env: dict[str, str],
    python_executable: str | None = None,
    pythonpath: str | None = None,
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    merged_env = dict(env)
    if pythonpath:
        merged_env["PYTHONPATH"] = pythonpath
    config = {
        "mcpServers": {
            server_name: {
                "command": python_executable or sys.executable,
                "args": ["-m", module],
                "env": merged_env,
            }
        }
    }
    path.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path
