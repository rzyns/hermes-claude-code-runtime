from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .policy import allowed_tools_for_tier, build_run_policy, write_mcp_config, write_run_policy

FAILURE_REASONS = {
    "auth_expired",
    "model_unavailable",
    "credit_or_limit_exhausted",
    "rate_limited",
    "timeout",
    "cli_version_unsupported",
    "cli_flag_probe_failed",
    "json_parse_failed",
    "permission_denied",
    "mcp_unavailable",
    "mcp_tool_denied",
    "mcp_tool_not_found",
    "budget_exceeded",
    "model_unavailable",
    "unknown_cli_error",
}

REDACTION_PATTERNS_VERSION = "claude-code-runtime-redaction.v1"


def utc_now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def sha256_file(path: Path) -> str | None:
    if not path.exists():
        return None
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def write_json(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


DEFAULT_CLAUDE_MODEL = "opus"


@dataclasses.dataclass(frozen=True)
class RunConfig:
    tier: str
    effort: str
    brief_path: Path
    contract_path: Path
    out_dir: Path
    claude_bin: str = "claude"
    model: str = DEFAULT_CLAUDE_MODEL
    max_turns: int = 1
    max_budget_usd: float = 5.0
    timeout_seconds: int = 900
    tools: str = ""
    allowed_tools: tuple[str, ...] = ()
    use_mcp: bool = False
    input_artifacts: tuple[Path, ...] = ()
    mcp_token: str | None = None
    mcp_server_name: str = "hermes_run"


@dataclasses.dataclass(frozen=True)
class RunResult:
    status: str
    run_dir: Path
    failure_reason: str | None
    session_id: str | None = None


class ClaudeCodeRunner:
    """Small Claude Code runner that preserves durable run evidence."""

    def run(self, config: RunConfig) -> RunResult:
        self._validate_config(config)
        run_dir, run_id, attempt = self._prepare_run_dir(config.out_dir)
        created_at = utc_now()
        run_dir.mkdir(parents=True, exist_ok=True)
        artifacts_dir = run_dir / "artifacts"
        artifacts_dir.mkdir(exist_ok=True)

        brief_dst = run_dir / "brief.md"
        contract_dst = run_dir / "contract.md"
        shutil.copyfile(config.brief_path, brief_dst)
        shutil.copyfile(config.contract_path, contract_dst)
        if config.use_mcp:
            self._prepare_mcp_files(config, run_dir, run_id)

        child_env = self._child_env()
        version = self._claude_version(config.claude_bin, child_env)
        argv = self._argv(config, run_dir)
        command_record = {
            "schema_version": "claude-code-command.v1",
            "argv_redacted": self._redacted_argv(argv, brief_dst),
            "stdin_path": "brief.md",
            "env_policy": "minimal",
            "env_allowlist": sorted(child_env),
            "cwd": str(run_dir),
        }
        write_json(run_dir / "command.json", command_record)

        metadata = self._base_metadata(config, run_dir, run_id, attempt, created_at, version)
        write_json(run_dir / "metadata.json", metadata)

        brief_text = brief_dst.read_text(encoding="utf-8")
        stderr = ""
        envelope: dict[str, Any]
        status = "failed"
        failure_reason: str | None = None
        result_text = ""
        try:
            cp = subprocess.run(
                argv,
                cwd=run_dir,
                input=brief_text,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=child_env,
                timeout=config.timeout_seconds,
                check=False,
            )
            stderr = cp.stderr
            if cp.returncode != 0:
                try:
                    envelope = json.loads(cp.stdout)
                except json.JSONDecodeError:
                    envelope = {"raw_stdout": cp.stdout, "raw_stderr": cp.stderr, "returncode": cp.returncode}
                failure_payload = dict(envelope) if isinstance(envelope, dict) else {"raw_stderr": cp.stderr, "raw_stdout": cp.stdout}
                if cp.stderr:
                    failure_payload.setdefault("raw_stderr", cp.stderr)
                failure_reason = self._classify_failure(failure_payload)
            else:
                try:
                    envelope = json.loads(cp.stdout)
                except json.JSONDecodeError as exc:
                    envelope = {"raw_stdout": cp.stdout, "parse_error": str(exc)}
                    failure_reason = "json_parse_failed"
                else:
                    if envelope.get("is_error"):
                        status = "failed"
                        failure_reason = self._classify_failure(json.dumps(envelope, ensure_ascii=False))
                    else:
                        status = "succeeded"
                        result_text = str(envelope.get("result", ""))
        except subprocess.TimeoutExpired as exc:
            stderr = (exc.stderr or "") if isinstance(exc.stderr, str) else ""
            envelope = {"timeout_seconds": config.timeout_seconds}
            failure_reason = "timeout"

        (run_dir / "stderr.log").write_text(stderr, encoding="utf-8")
        write_json(run_dir / "envelope.json", envelope)
        (run_dir / "result.md").write_text(result_text.rstrip("\n") + ("\n" if result_text else ""), encoding="utf-8")

        completed_at = utc_now()
        metadata.update(
            {
                "completed_at": completed_at,
                "status": status,
                "failure_reason": failure_reason,
                "session_id": envelope.get("session_id") if isinstance(envelope, dict) else None,
                "total_cost_usd": envelope.get("total_cost_usd") if isinstance(envelope, dict) else None,
                "duration_ms": envelope.get("duration_ms") if isinstance(envelope, dict) else None,
                "model_usage": envelope.get("modelUsage") if isinstance(envelope, dict) else None,
                "brief_sha256": sha256_file(brief_dst),
                "contract_sha256": sha256_file(contract_dst),
                "envelope_sha256": sha256_file(run_dir / "envelope.json"),
                "result_sha256": sha256_file(run_dir / "result.md"),
            }
        )
        write_json(run_dir / "metadata.json", metadata)
        write_json(
            run_dir / "ledger-entry.json",
            {
                "schema_version": "claude-code-usage-ledger.v1",
                "run_id": run_id,
                "attempt": attempt,
                "status": status,
                "model_source": "claude-code-cli",
                "primary_model": config.model,
                "fallback_used": False,
                "total_cost_usd": metadata["total_cost_usd"],
                "duration_ms": metadata["duration_ms"],
                "failure_reason": failure_reason,
            },
        )
        return RunResult(status=status, run_dir=run_dir, failure_reason=failure_reason, session_id=metadata["session_id"])

    def _prepare_run_dir(self, out_dir: Path) -> tuple[Path, str, int]:
        out_dir = out_dir.resolve()
        run_id = out_dir.name
        if not out_dir.exists() or not any(out_dir.iterdir()):
            return out_dir, run_id, 1
        attempts = out_dir / "attempts"
        attempts.mkdir(exist_ok=True)
        n = 2
        while (attempts / str(n)).exists():
            n += 1
        return attempts / str(n), run_id, n

    def _claude_version(self, claude_bin: str, child_env: dict[str, str]) -> str | None:
        try:
            cp = subprocess.run([claude_bin, "--version"], text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=child_env, timeout=30)
        except Exception:
            return None
        return cp.stdout.strip() or cp.stderr.strip() or None

    def _child_env(self) -> dict[str, str]:
        allowed_keys = {
            "HOME",
            "PATH",
            "USER",
            "LOGNAME",
            "SHELL",
            "LANG",
            "LC_ALL",
            "TERM",
            "TMPDIR",
            "XDG_CONFIG_HOME",
            "XDG_CACHE_HOME",
            "XDG_DATA_HOME",
            "XDG_RUNTIME_DIR",
            "SSH_AUTH_SOCK",
            "CLAUDE_CONFIG_DIR",
        }
        env = {key: value for key, value in os.environ.items() if key in allowed_keys and value}
        env.setdefault("PATH", os.defpath)
        home = os.path.expanduser("~")
        if home and home != "~":
            env.setdefault("HOME", home)
        return env

    def _argv(self, config: RunConfig, run_dir: Path) -> list[str]:
        argv = [
            config.claude_bin,
            "--model",
            config.model,
            "--effort",
            config.effort,
            "-p",
            "--append-system-prompt-file",
            "contract.md",
        ]
        if not config.use_mcp:
            argv.extend(["--tools", self._validated_tools_argument(config)])
        if config.use_mcp:
            argv.extend(["--mcp-config", "mcp-config.json", "--strict-mcp-config"])
            allowed_tools = self._validated_allowed_tools(config)
            if allowed_tools:
                argv.extend(["--allowedTools", ",".join(allowed_tools)])
        argv.extend(
            [
                "--max-turns",
                str(config.max_turns),
                "--max-budget-usd",
                str(config.max_budget_usd),
                "--output-format",
                "json",
            ]
        )
        return argv

    def _redacted_argv(self, argv: list[str], brief_path: Path) -> list[str]:
        redacted = list(argv)
        redacted.append(f"<stdin:{brief_path.name}>")
        return redacted

    def _validate_config(self, config: RunConfig) -> None:
        if not re.fullmatch(r"[A-Za-z0-9_-]+", config.mcp_server_name):
            raise ValueError("mcp_server_name must match [A-Za-z0-9_-]+")
        self._validated_tools_argument(config)
        self._validated_allowed_tools(config)

    def _validated_tools_argument(self, config: RunConfig) -> str:
        if config.tools.strip():
            raise ValueError("native Claude tools are not allowed by claude-code-runtime")
        return ""

    def _expected_mcp_allowed_tools(self, config: RunConfig) -> list[str]:
        return [f"mcp__{config.mcp_server_name}__{tool}" for tool in allowed_tools_for_tier(config.tier)]

    def _validated_allowed_tools(self, config: RunConfig) -> list[str]:
        provided = list(config.allowed_tools)
        if not config.use_mcp:
            if provided:
                raise ValueError("allowed_tools overrides require MCP mode")
            return []
        expected = self._expected_mcp_allowed_tools(config)
        expected_set = set(expected)
        if provided:
            if not set(provided).issubset(expected_set):
                raise ValueError("allowed_tools override must be a subset of tier-derived MCP tools")
            if any("," in tool for tool in provided):
                raise ValueError("allowed_tools entries must not contain commas")
            return provided
        if any("," in tool for tool in expected):
            raise ValueError("generated allowed_tools entries must not contain commas")
        return expected

    def _effective_allowed_tools(self, config: RunConfig) -> list[str]:
        return self._validated_allowed_tools(config)

    def _prepare_mcp_files(self, config: RunConfig, run_dir: Path, run_id: str) -> None:
        input_root = run_dir / "input_artifacts"
        output_root = run_dir / "artifacts"
        input_root.mkdir(parents=True, exist_ok=True)
        output_root.mkdir(parents=True, exist_ok=True)
        for source in config.input_artifacts:
            shutil.copyfile(source, input_root / Path(source).name)
        token = config.mcp_token or secrets.token_urlsafe(32)
        policy = build_run_policy(
            run_id=run_id,
            run_root=run_dir,
            tier=config.tier,
            token=token,
            input_roots=[input_root],
            output_root=output_root,
        )
        policy_path = write_run_policy(run_dir / "policy.json", policy)
        write_mcp_config(
            run_dir / "mcp-config.json",
            server_name=config.mcp_server_name,
            module="claude_code_runtime.server",
            env={
                "HERMES_RUN_ID": run_id,
                "HERMES_RUN_ROOT": str(run_dir),
                "HERMES_RUN_TOKEN": token,
                "HERMES_RUN_TIER": config.tier,
                "HERMES_RUN_POLICY": str(policy_path),
            },
            python_executable=sys.executable,
            pythonpath=str(Path(__file__).resolve().parents[1]),
        )

    def _base_metadata(self, config: RunConfig, run_dir: Path, run_id: str, attempt: int, created_at: str, version: str | None) -> dict[str, Any]:
        return {
            "schema_version": "hermes-claude-code-runner.v1",
            "run_id": run_id,
            "attempt": attempt,
            "created_at": created_at,
            "completed_at": None,
            "status": "running",
            "failure_reason": None,
            "cwd": str(run_dir),
            "repo_snapshot_path": None,
            "contract_version": "claude-code-contract.v1",
            "claude_code_version": version,
            "model": config.model,
            "model_source": "claude-code-cli",
            "effort": config.effort,
            "permission_tier": config.tier,
            "tools": config.tools,
            "allowed_tools": self._effective_allowed_tools(config),
            "mcp_config_path": str(run_dir / "mcp-config.json") if config.use_mcp else None,
            "strict_mcp_config": bool(config.use_mcp),
            "policy_path": str(run_dir / "policy.json") if config.use_mcp else None,
            "policy_sha256": sha256_file(run_dir / "policy.json") if config.use_mcp else None,
            "scrub_manifest_path": str(run_dir / "scrub_manifest.json") if (run_dir / "scrub_manifest.json").exists() else None,
            "scrub_manifest_sha256": sha256_file(run_dir / "scrub_manifest.json"),
            "redaction_patterns_version": REDACTION_PATTERNS_VERSION,
            "max_turns": config.max_turns,
            "max_budget_usd": config.max_budget_usd,
            "timeout_seconds": config.timeout_seconds,
            "session_id": None,
            "total_cost_usd": None,
            "duration_ms": None,
            "model_usage": None,
            "brief_sha256": None,
            "contract_sha256": None,
            "envelope_sha256": None,
            "result_sha256": None,
        }

    def _classify_failure(self, failure: Any) -> str:
        if isinstance(failure, dict):
            explicit_reason = failure.get("failure_reason")
            if explicit_reason in FAILURE_REASONS:
                return str(explicit_reason)
            if failure.get("terminal_reason") == "max_turns" or failure.get("subtype") == "error_max_turns":
                return "unknown_cli_error"
            permission_denials = failure.get("permission_denials")
            if permission_denials:
                return "permission_denied"
            failure = json.dumps(failure, ensure_ascii=False)
        text = str(failure)
        lowered = text.lower()
        for reason in ("mcp_tool_denied", "mcp_tool_not_found", "mcp_unavailable"):
            if reason in lowered:
                return reason
        if "rate" in lowered and "limit" in lowered:
            return "rate_limited"
        if "credit" in lowered or "quota" in lowered:
            return "credit_or_limit_exhausted"
        if "permission denied" in lowered or "permission_denied" in lowered or "access denied" in lowered:
            return "permission_denied"
        if "budget" in lowered:
            return "budget_exceeded"
        if "model" in lowered and ("unavailable" in lowered or "may not exist" in lowered or "not have access" in lowered):
            return "model_unavailable"
        return "unknown_cli_error"
