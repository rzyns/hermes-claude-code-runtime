from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from .policy import POLICY_SCHEMA_VERSION, REDACTION_PATTERNS_VERSION, allowed_tools_for_tier, verify_token

SENSITIVE_KEY_PATTERN = r"(?:[A-Za-z0-9_-]*(?:api[_-]?key|private[_-]?key|key[_-]?material|secret|password|passwd|token|session[_-]?id|cookie|auth(?:orization)?)[A-Za-z0-9_-]*)"
SENSITIVE_KEYS = {
    "api_key",
    "apikey",
    "secret",
    "password",
    "passwd",
    "oauth_access_token",
    "oauth_refresh_token",
    "access_token",
    "refresh_token",
    "token",
    "session_id",
    "sessionid",
    "cookie",
}

SECRET_PATTERNS = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.DOTALL),
    re.compile(r"(?i)(authorization\s*[:=]\s*)[^\n]+"),
    re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/-]{12,}"),
    re.compile(r"(?i)(cookie:\s*)[^\n]+"),
    re.compile(rf"(?i)([\"']?{SENSITIVE_KEY_PATTERN}[\"']?\s*[:=]\s*)[\"'][^\"'\n]+[\"']"),
    re.compile(rf"(?i)([\"']?{SENSITIVE_KEY_PATTERN}[\"']?\s*[:=]\s*)[^\s,}}\]\n]+"),
    re.compile(r"gh[pousr]_[A-Za-z0-9_]{12,}"),
    re.compile(r"(?:sk-ant|sk-proj|hf|fal)-[A-Za-z0-9_-]{12,}"),
]

KNOWN_TOOLS = {
    "get_run_context",
    "emit_event",
    "submit_artifact",
    "list_input_artifacts",
    "read_input_artifact",
}

EVENT_KINDS = {"progress", "finding", "blocked", "warning", "note"}


def utc_now() -> str:
    from datetime import UTC

    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def redact_text(text: str) -> str:
    redacted = text
    for pattern in SECRET_PATTERNS:
        redacted = pattern.sub(lambda m: f"{m.group(1) if m.lastindex else ''}[REDACTED]", redacted)
    return redacted


def is_sensitive_key(key: Any) -> bool:
    with_word_boundaries = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", str(key))
    normalized = re.sub(r"[^a-z0-9]", "_", with_word_boundaries.lower()).strip("_")
    collapsed = normalized.replace("_", "")
    parts = [part for part in normalized.split("_") if part]
    if normalized in SENSITIVE_KEYS or collapsed in SENSITIVE_KEYS:
        return True
    if "apikey" in collapsed or "authorization" in collapsed or "privatekey" in collapsed or "keymaterial" in collapsed:
        return True
    if any(part in {"token", "secret", "password", "passwd", "cookie", "auth"} for part in parts):
        return True
    if collapsed.endswith("token") or collapsed.endswith("secret") or collapsed.endswith("password") or collapsed.endswith("cookie"):
        return True
    if "sessionid" in collapsed:
        return True
    return False


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def write_json_line(path: Path, obj: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(obj, ensure_ascii=False, sort_keys=True) + "\n")


@dataclasses.dataclass
class ToolError(Exception):
    failure_reason: str
    message: str

    def __str__(self) -> str:
        return f"{self.failure_reason}: {self.message}"


class HermesRunServer:
    def __init__(
        self,
        *,
        policy_path: Path,
        run_token: str,
        expected_run_id: str | None = None,
        expected_run_root: Path | None = None,
        expected_tier: str | None = None,
    ):
        self.policy_path = policy_path.resolve()
        self.policy = json.loads(self.policy_path.read_text(encoding="utf-8"))
        self.run_token = run_token
        self.expected_run_id = expected_run_id
        self.expected_run_root = expected_run_root.resolve() if expected_run_root is not None else None
        self.expected_tier = expected_tier
        self.run_root = Path(self.policy["run_root"]).resolve()
        self.events_path = self.run_root / "events.ndjson"
        self._validate_startup()

    @classmethod
    def from_env(cls) -> "HermesRunServer":
        required = ["HERMES_RUN_ID", "HERMES_RUN_ROOT", "HERMES_RUN_TOKEN", "HERMES_RUN_TIER", "HERMES_RUN_POLICY"]
        missing = [name for name in required if not os.environ.get(name)]
        if missing:
            raise ToolError("mcp_unavailable", f"missing required environment variables: {', '.join(missing)}")
        return cls(
            policy_path=Path(os.environ["HERMES_RUN_POLICY"]),
            run_token=os.environ["HERMES_RUN_TOKEN"],
            expected_run_id=os.environ["HERMES_RUN_ID"],
            expected_run_root=Path(os.environ["HERMES_RUN_ROOT"]),
            expected_tier=os.environ["HERMES_RUN_TIER"],
        )

    def _validate_startup(self) -> None:
        if self.policy.get("schema_version") != POLICY_SCHEMA_VERSION:
            raise ToolError("mcp_unavailable", "unsupported policy schema")
        if self.policy.get("redaction_patterns_version") != REDACTION_PATTERNS_VERSION:
            raise ToolError("mcp_unavailable", "redaction pattern version mismatch")
        policy_root = Path(self.policy["run_root"]).resolve()
        if policy_root != self.run_root:
            raise ToolError("mcp_unavailable", "run root mismatch")
        if self.expected_run_id is not None and self.expected_run_id != self.policy.get("run_id"):
            raise ToolError("mcp_unavailable", "environment run id does not match policy")
        if self.expected_run_root is not None and self.expected_run_root != self.run_root:
            raise ToolError("mcp_unavailable", "environment run root does not match policy")
        if self.expected_tier is not None and self.expected_tier != self.policy.get("tier"):
            raise ToolError("mcp_unavailable", "environment tier does not match policy")
        try:
            tier_allowed_tools = set(allowed_tools_for_tier(str(self.policy.get("tier"))))
        except (KeyError, ValueError) as exc:
            raise ToolError("mcp_unavailable", "unknown policy tier") from exc
        declared_allowed_tools = set(self.policy.get("allowed_tools", []))
        if not declared_allowed_tools.issubset(KNOWN_TOOLS):
            raise ToolError("mcp_unavailable", "policy declares unknown tools")
        if not declared_allowed_tools.issubset(tier_allowed_tools):
            raise ToolError("mcp_unavailable", "policy broadens tools beyond tier")
        if self.run_root not in [self.policy_path, *self.policy_path.parents]:
            raise ToolError("mcp_unavailable", "policy path must be inside run root")
        for root in self._validated_input_roots("startup", startup=True):
            if root == self.run_root:
                raise ToolError("mcp_unavailable", "input roots must be confined under run root")
        output_root = self._validated_output_root("startup", startup=True)
        if output_root == self.run_root:
            raise ToolError("mcp_unavailable", "output root must be confined under run root")
        if not verify_token(self.policy, self.run_token):
            self._log_denial("startup", "mcp_tool_denied", "invalid or expired run token", {})
            raise ToolError("mcp_tool_denied", "invalid or expired run token")

    def _validate_call_token(self) -> None:
        if not verify_token(self.policy, self.run_token):
            self._log_denial("token", "mcp_tool_denied", "invalid or expired run token", {})
            raise ToolError("mcp_tool_denied", "invalid or expired run token")

    def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        self._validate_call_token()
        if name not in KNOWN_TOOLS:
            self._log_denial(name, "mcp_tool_not_found", "tool is not registered", arguments)
            raise ToolError("mcp_tool_not_found", f"unknown tool: {name}")
        if name not in set(self.policy.get("allowed_tools", [])):
            self._log_denial(name, "mcp_tool_denied", "tool is unavailable for tier", arguments)
            raise ToolError("mcp_tool_denied", f"tool unavailable for tier: {name}")
        self._validate_tool_arguments(name, arguments)
        if name == "get_run_context":
            return self.get_run_context()
        if name == "emit_event":
            return self.emit_event(arguments)
        if name == "submit_artifact":
            return self.submit_artifact(arguments)
        if name == "list_input_artifacts":
            return self.list_input_artifacts()
        if name == "read_input_artifact":
            return self.read_input_artifact(arguments)
        raise AssertionError(name)

    def tool_specs(self) -> list[dict[str, Any]]:
        schemas = self._tool_input_schemas()
        specs = []
        for name in self.policy.get("allowed_tools", []):
            specs.append(
                {
                    "name": name,
                    "description": f"Hermes run-scoped {name}",
                    "inputSchema": schemas[name],
                }
            )
        return specs

    def _tool_input_schemas(self) -> dict[str, dict[str, Any]]:
        return {
            "get_run_context": {"type": "object", "properties": {}, "additionalProperties": False},
            "emit_event": {
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": sorted(EVENT_KINDS)},
                    "message": {"type": "string"},
                    "data": {"type": "object"},
                },
                "required": ["kind", "message"],
                "additionalProperties": False,
            },
            "submit_artifact": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "kind": {"type": "string"},
                    "content": {"type": "string"},
                    "metadata": {"type": "object"},
                },
                "required": ["name", "content"],
                "additionalProperties": False,
            },
            "list_input_artifacts": {"type": "object", "properties": {}, "additionalProperties": False},
            "read_input_artifact": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "offset": {"type": "integer", "minimum": 1},
                    "limit": {"type": "integer", "minimum": 1},
                },
                "required": ["path"],
                "additionalProperties": False,
            },
        }

    def _validate_tool_arguments(self, name: str, arguments: Any) -> None:
        schema = self._tool_input_schemas()[name]
        if not isinstance(arguments, dict):
            self._deny(name, "malformed tool arguments", {"argument_type": type(arguments).__name__})
        properties = schema.get("properties", {})
        required = set(schema.get("required", []))
        missing = sorted(key for key in required if key not in arguments)
        extra = sorted(set(arguments) - set(properties)) if schema.get("additionalProperties") is False else []
        errors: list[str] = []
        if missing:
            errors.append("missing required: " + ",".join(missing))
        if extra:
            errors.append("unexpected properties: " + ",".join(extra))
        for key, value in arguments.items():
            if key not in properties:
                continue
            expected_type = properties[key].get("type")
            if expected_type == "string" and not isinstance(value, str):
                errors.append(f"{key} must be string")
            elif expected_type == "string" and "\x00" in value:
                errors.append(f"{key} must not contain NUL")
            elif expected_type == "object" and not isinstance(value, dict):
                errors.append(f"{key} must be object")
            elif expected_type == "integer":
                minimum = int(properties[key].get("minimum", -(2**63)))
                if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
                    errors.append(f"{key} must be integer >= {minimum}")
        if errors:
            self._deny(name, "malformed tool arguments", {"arguments": arguments, "errors": errors})

    def get_run_context(self) -> dict[str, Any]:
        return {
            "run_id": self.policy["run_id"],
            "tier": self.policy["tier"],
            "policy_version": self.policy.get("policy_version", self.policy.get("schema_version")),
            "artifact_roots": [self._rel(Path(self.policy["allowed_output_root"]))],
            "input_artifacts": self.list_input_artifacts()["artifacts"] if "list_input_artifacts" in self.policy.get("allowed_tools", []) else [],
            "approval_policy": self.policy.get("approval_policy"),
            "budget_policy": {
                "max_read_bytes": self.policy.get("max_read_bytes"),
                "max_artifact_bytes": self.policy.get("max_artifact_bytes"),
            },
        }

    def emit_event(self, arguments: dict[str, Any]) -> dict[str, Any]:
        kind = str(arguments.get("kind", ""))
        if kind not in EVENT_KINDS:
            self._deny("emit_event", f"unknown event kind: {kind}", arguments)
        event_id = self._next_event_id()
        record = {
            "schema_version": "claude-code-runtime-event.v1",
            "event_id": event_id,
            "run_id": self.policy["run_id"],
            "tool": "emit_event",
            "kind": kind,
            "message": redact_text(str(arguments.get("message", ""))),
            "data": self._redact_json(arguments.get("data", {})),
            "created_at": utc_now(),
        }
        write_json_line(self.events_path, record)
        return {"event_id": event_id, "recorded_at": record["created_at"]}

    def submit_artifact(self, arguments: dict[str, Any]) -> dict[str, Any]:
        name_value = arguments.get("name")
        if not isinstance(name_value, str) or not name_value.strip():
            self._deny("submit_artifact", "artifact name is required", arguments)
        if "content" not in arguments:
            self._deny("submit_artifact", "artifact content is required", arguments)
        name = name_value.strip()
        content = str(arguments.get("content") or "")
        if "\x00" in content:
            self._deny("submit_artifact", "binary artifact content rejected", {"name": name})
        max_bytes = int(self.policy.get("max_artifact_bytes", 64_000))
        data = redact_text(content).encode("utf-8")
        if len(data) > max_bytes:
            self._deny("submit_artifact", "artifact exceeds configured size limit", {"name": name, "bytes": len(data)})
        output_root = self._validated_output_root("submit_artifact")
        try:
            target = self._safe_output_path(output_root, name)
        except ToolError as exc:
            self._log_denial("submit_artifact", exc.failure_reason, exc.message, {"name": name})
            raise
        self._write_output_file(target, data)
        digest = sha256_bytes(data)
        artifact_id = f"art_{digest[:12]}"
        self._log_tool_result("submit_artifact", {"path": self._rel(target), "sha256": digest, "bytes": len(data)})
        return {"artifact_id": artifact_id, "path": self._rel(target), "sha256": digest}

    def list_input_artifacts(self) -> dict[str, Any]:
        artifacts: list[dict[str, Any]] = []
        for root in self._validated_input_roots("list_input_artifacts"):
            for path in sorted(p for p in root.rglob("*") if p.is_file()):
                if path.is_symlink():
                    continue
                rel = path.relative_to(root).as_posix()
                artifacts.append({"path": rel, "sha256": sha256_file(path), "bytes": path.stat().st_size})
        return {"artifacts": artifacts}

    def read_input_artifact(self, arguments: dict[str, Any]) -> dict[str, Any]:
        rel_path = str(arguments.get("path") or "")
        try:
            offset = self._positive_int_arg(arguments, "offset", 1)
            requested_limit = self._positive_int_arg(arguments, "limit", int(self.policy.get("max_read_lines", 2000)))
        except (TypeError, ValueError) as exc:
            self._log_denial("read_input_artifact", "mcp_tool_denied", "invalid read pagination", arguments)
            raise ToolError("mcp_tool_denied", "invalid read pagination") from exc
        limit = min(requested_limit, int(self.policy.get("max_read_lines", 2000)))
        path = self._resolve_input_path(rel_path)
        data = path.read_bytes()
        max_bytes = int(self.policy.get("max_read_bytes", 64_000))
        if len(data) > max_bytes:
            self._deny("read_input_artifact", "input artifact exceeds configured size limit", {"path": rel_path, "bytes": len(data)})
        if b"\x00" in data:
            self._log_denial("read_input_artifact", "mcp_tool_denied", "binary input artifact rejected", {"path": rel_path})
            raise ToolError("mcp_tool_denied", "binary input artifact rejected")
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            self._log_denial("read_input_artifact", "mcp_tool_denied", "binary input artifact rejected", {"path": rel_path})
            raise ToolError("mcp_tool_denied", "binary input artifact rejected") from exc
        lines = text.splitlines(keepends=True)
        content = redact_text("".join(lines[offset - 1 : offset - 1 + limit]))
        digest = sha256_file(path)
        self._log_tool_result("read_input_artifact", {"path": rel_path, "sha256": digest, "bytes": len(data)})
        return {"path": rel_path, "offset": offset, "limit": limit, "content": content, "sha256": digest}

    def _safe_output_path(self, output_root: Path, name: str) -> Path:
        candidate = Path(name)
        if candidate == Path(".") or not candidate.parts or candidate.is_absolute() or ".." in candidate.parts:
            raise ToolError("mcp_tool_denied", "artifact path traversal rejected")
        raw_path = output_root / candidate
        self._reject_unsafe_output_ancestors(output_root, raw_path)
        self._reject_unsafe_existing_output_target(raw_path)
        path = raw_path.resolve(strict=False)
        if path == output_root or output_root not in [path, *path.parents]:
            raise ToolError("mcp_tool_denied", "artifact path outside output root")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
        except (FileExistsError, NotADirectoryError) as exc:
            raise ToolError("mcp_tool_denied", "artifact parent path is not a directory") from exc
        except OSError as exc:
            raise ToolError("mcp_tool_denied", "artifact parent directory creation failed") from exc
        if not os.path.lexists(raw_path):
            return path
        stem = path.stem
        suffix = path.suffix
        parent = path.parent
        n = 2
        while True:
            versioned = parent / f"{stem}.{n}{suffix}"
            self._reject_unsafe_existing_output_target(versioned)
            versioned_resolved = versioned.resolve(strict=False)
            if versioned_resolved == output_root or output_root not in [versioned_resolved, *versioned_resolved.parents]:
                raise ToolError("mcp_tool_denied", "artifact path outside output root")
            if not os.path.lexists(versioned):
                return versioned
            n += 1

    def _reject_unsafe_output_ancestors(self, output_root: Path, raw_path: Path) -> None:
        for parent in raw_path.parents:
            if parent == output_root:
                break
            if os.path.lexists(parent) and (parent.is_symlink() or not parent.is_dir()):
                raise ToolError("mcp_tool_denied", "artifact parent path is not a directory")

    def _reject_unsafe_existing_output_target(self, path: Path) -> None:
        if os.path.lexists(path) and (path.is_symlink() or path.is_dir()):
            raise ToolError("mcp_tool_denied", "artifact unsafe existing target rejected")

    def _resolve_input_path(self, rel_path: str) -> Path:
        candidate = Path(rel_path)
        if not rel_path or candidate.is_absolute() or ".." in candidate.parts:
            self._log_denial("read_input_artifact", "mcp_tool_denied", "input path traversal rejected", {"path": rel_path})
            raise ToolError("mcp_tool_denied", "input path traversal rejected")
        for root in self._validated_input_roots("read_input_artifact"):
            raw = root / candidate
            if raw.is_symlink():
                self._log_denial("read_input_artifact", "mcp_tool_denied", "input symlink rejected", {"path": rel_path})
                raise ToolError("mcp_tool_denied", "input symlink rejected")
            try:
                resolved = raw.resolve(strict=True)
            except FileNotFoundError:
                continue
            if root not in [resolved, *resolved.parents]:
                continue
            if not resolved.is_file():
                self._log_denial("read_input_artifact", "mcp_tool_denied", "input path is not a file", {"path": rel_path})
                raise ToolError("mcp_tool_denied", "input path is not a file")
            return resolved
        self._log_denial("read_input_artifact", "mcp_tool_denied", "input path outside allowed roots", {"path": rel_path})
        raise ToolError("mcp_tool_denied", "input path outside allowed roots")

    def _validated_input_roots(self, tool: str, *, startup: bool = False) -> list[Path]:
        return [self._validate_confined_root(Path(root), tool, "input", startup=startup) for root in self.policy.get("allowed_input_roots", [])]

    def _validated_output_root(self, tool: str, *, startup: bool = False) -> Path:
        return self._validate_confined_root(Path(self.policy["allowed_output_root"]), tool, "output", startup=startup)

    def _validate_confined_root(self, raw_root: Path, tool: str, kind: str, *, startup: bool = False) -> Path:
        try:
            resolved = raw_root.resolve(strict=True)
        except FileNotFoundError as exc:
            message = f"{kind} root missing"
            if startup:
                raise ToolError("mcp_unavailable", message) from exc
            self._log_denial(tool, "mcp_tool_denied", message, {"root": str(raw_root)})
            raise ToolError("mcp_tool_denied", message) from exc
        if resolved == self.run_root or self.run_root not in [resolved, *resolved.parents]:
            message = f"{kind} root escaped run root"
            if startup:
                raise ToolError("mcp_unavailable", message)
            self._log_denial(tool, "mcp_tool_denied", message, {"root": str(raw_root)})
            raise ToolError("mcp_tool_denied", message)
        if raw_root.is_symlink():
            message = f"{kind} root symlink rejected"
            if startup:
                raise ToolError("mcp_unavailable", message)
            self._log_denial(tool, "mcp_tool_denied", message, {"root": str(raw_root)})
            raise ToolError("mcp_tool_denied", message)
        if not resolved.is_dir():
            message = f"{kind} root is not a directory"
            if startup:
                raise ToolError("mcp_unavailable", message)
            self._log_denial(tool, "mcp_tool_denied", message, {"root": str(raw_root)})
            raise ToolError("mcp_tool_denied", message)
        return resolved

    def _write_output_file(self, target: Path, data: bytes) -> None:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        try:
            fd = os.open(target, flags, 0o600)
        except FileExistsError as exc:
            self._log_denial("submit_artifact", "mcp_tool_denied", "artifact unsafe existing target rejected", {"path": self._rel(target)})
            raise ToolError("mcp_tool_denied", "artifact unsafe existing target rejected") from exc
        except OSError as exc:
            self._log_denial("submit_artifact", "mcp_tool_denied", "artifact write failed safely", {"path": self._rel(target)})
            raise ToolError("mcp_tool_denied", "artifact write failed safely") from exc
        with os.fdopen(fd, "wb") as f:
            f.write(data)

    def _positive_int_arg(self, arguments: dict[str, Any], name: str, default: int) -> int:
        value = arguments.get(name, default)
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ValueError(f"{name} must be a positive integer")
        return value

    def _rel(self, path: Path) -> str:
        path = path.resolve()
        try:
            return path.relative_to(self.run_root).as_posix()
        except ValueError:
            return str(path)

    def _next_event_id(self) -> str:
        if not self.events_path.exists():
            return "evt_1"
        count = sum(1 for _ in self.events_path.open(encoding="utf-8"))
        return f"evt_{count + 1}"

    def _redact_json(self, value: Any, *, key: Any | None = None) -> Any:
        if key is not None and is_sensitive_key(key):
            return "[REDACTED]"
        if isinstance(value, str):
            return redact_text(value)
        if isinstance(value, list):
            return [self._redact_json(item) for item in value]
        if isinstance(value, dict):
            return {str(k): self._redact_json(v, key=k) for k, v in value.items()}
        return value

    def _log_tool_result(self, tool: str, result: dict[str, Any]) -> None:
        write_json_line(
            self.events_path,
            {
                "schema_version": "claude-code-runtime-event.v1",
                "event_id": self._next_event_id(),
                "run_id": self.policy["run_id"],
                "tool": tool,
                "kind": "note",
                "result": self._redact_json(result),
                "created_at": utc_now(),
            },
        )

    def _log_denial(self, tool: str, failure_reason: str, message: str, arguments: dict[str, Any]) -> None:
        write_json_line(
            self.events_path,
            {
                "schema_version": "claude-code-runtime-event.v1",
                "event_id": self._next_event_id(),
                "run_id": self.policy.get("run_id"),
                "tool": tool,
                "kind": "blocked",
                "failure_reason": failure_reason,
                "message": message,
                "arguments": self._redact_json(arguments),
                "created_at": utc_now(),
            },
        )

    def _deny(self, tool: str, message: str, arguments: dict[str, Any]) -> None:
        self._log_denial(tool, "mcp_tool_denied", message, arguments)
        raise ToolError("mcp_tool_denied", message)


def _mcp_success(request_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def _mcp_error(request_id: Any, code: int, message: str, data: dict[str, Any] | None = None) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if data:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": request_id, "error": error}


def handle_jsonrpc(server: HermesRunServer, request: dict[str, Any]) -> dict[str, Any] | None:
    request_id = request.get("id")
    method = request.get("method")
    if request_id is None and str(method).startswith("notifications/"):
        return None
    if method == "initialize":
        return _mcp_success(
            request_id,
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "claude-code-runtime", "version": "0.1.0"},
            },
        )
    if method == "tools/list":
        return _mcp_success(request_id, {"tools": server.tool_specs()})
    if method == "tools/call":
        raw_params = request.get("params") if "params" in request else None
        if raw_params is None or not isinstance(raw_params, dict):
            try:
                server._log_denial("tools/call", "mcp_tool_denied", "malformed tools/call params", {"params_type": type(raw_params).__name__})
            except Exception:
                pass
            return _mcp_error(request_id, -32602, "malformed tools/call params", {"failure_reason": "mcp_tool_denied"})
        params = raw_params
        name = str(params.get("name") or "")
        if "arguments" not in params:
            raw_arguments = {}
        else:
            raw_arguments = params.get("arguments")
        if not isinstance(raw_arguments, dict):
            tool_name = name or "tools/call"
            try:
                server._log_denial(tool_name, "mcp_tool_denied", "malformed tool arguments", {"argument_type": type(raw_arguments).__name__})
            except Exception:
                pass
            return _mcp_error(request_id, -32602, "malformed tool arguments", {"failure_reason": "mcp_tool_denied"})
        arguments = raw_arguments
        try:
            result = server.call_tool(name, arguments)
        except ToolError as exc:
            return _mcp_error(request_id, -32000, exc.message, {"failure_reason": exc.failure_reason})
        return _mcp_success(
            request_id,
            {
                "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}],
                "isError": False,
            },
        )
    return _mcp_error(request_id, -32601, f"method not found: {method}", {"failure_reason": "mcp_tool_not_found"})


def main() -> int:
    try:
        server = HermesRunServer.from_env()
    except ToolError as exc:
        sys.stderr.write(str(exc) + "\n")
        return 1
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            request = json.loads(line)
            response = handle_jsonrpc(server, request)
        except Exception as exc:  # defensive JSON-RPC server boundary
            response = _mcp_error(None, -32603, str(exc), {"failure_reason": "unknown_cli_error"})
        if response is not None:
            sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
