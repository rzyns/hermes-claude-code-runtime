# Claude Code Runtime Plugin

Local Hermes plugin for using Claude Code as a delegated runtime rather than as a normal model provider.

## Boundary

This plugin exposes Claude Code through explicit Hermes workflow surfaces with durable evidence:

- model-callable Hermes tools for bounded review/analyze planning;
- a plugin CLI command for operator inspection and gated run control;
- profile-scoped run artifacts and registry state.

It is **not** a generic provider shim and does **not** grant Claude Code ambient Hermes authority.

## Implemented scope

### Public plugin surfaces

`register(ctx)` is side-effect-free. It must not create registry directories, mutate `~/.hermes/config.yaml`, enable the plugin, restart the gateway, call Claude Code, or perform external actions.

When the live `PluginContext` supports the surfaces, the plugin registers:

- tool `claude_code_runtime_status`
  - read-only path/status metadata only;
  - no state creation.
- tool `claude_code_runtime_review_dry_run`
  - plans a T0/T1 review/analyze run;
  - accepts only `tier`, `brief`, `run_id`, `model`, `effort`, and `workspace`;
  - schema uses `additionalProperties: false`;
  - handler ignores injected execution controls such as `execute`, `live_enabled`, or `claude_bin`;
  - never calls Claude Code, writes a registry row, or creates a run directory.
- tool `claude_code_runtime_list_runs`
  - read-only registry metadata listing;
  - accepts only optional `limit`;
  - does not initialize or migrate registry state.
- tool `claude_code_runtime_show_run`
  - read-only metadata for one run id;
  - accepts only `run_id`;
  - returns artifact pointer paths, not raw prompt bodies or token values.
- CLI command `hermes claude-code ...` when Hermes plugin CLI discovery is active.

### Runner adapter

The plugin carries the reviewed run-scoped Claude Code runner/MCP bridge internally under `claude_code_runtime.runner`, `claude_code_runtime.policy`, and `claude_code_runtime.server`.

The executable seam is `RunnerAdapter`:

- default `run_review(...)` is dry-run only and creates no profile state or run directory;
- `execute=True` is refused unless the adapter was constructed with `live_enabled=True`;
- tests exercise explicit execution only with a fake local Claude CLI;
- generated MCP configs point at `python -m claude_code_runtime.server`, not the prototype repo package;
- no broad native Claude tools such as `Bash`, `Read`, `Glob`, or `Grep` are added.

### Profile-scoped registry

The registry stores metadata and pointers only under the active profile home:

```text
$HERMES_HOME/state/claude-code-runtime/registry.sqlite
$HERMES_HOME/artifacts/claude-code-runtime/runs/<run-id>/...
```

Registry rows include fields such as run id, timestamps, status, origin metadata, workspace, Claude session id, Claude Code version, requested/resolved model, effort, tier, run directory, artifact pointer paths, total cost, and duration.

The registry does **not** store raw MCP tokens, prompt bodies, or secret values. `list` and `show` return read-only metadata and do not initialize or migrate state; if no registry exists, they return empty/not-found responses without creating directories. Registry writes refuse run and artifact pointer paths that escape the active profile's Claude Code runtime artifacts directory.

## Plugin-local CLI

Until the plugin is enabled through Hermes plugin discovery, the local CLI can be exercised directly:

```bash
PYTHONPATH=plugins/claude-code-runtime python -m claude_code_runtime.cli status
PYTHONPATH=plugins/claude-code-runtime python -m claude_code_runtime.cli list
PYTHONPATH=plugins/claude-code-runtime python -m claude_code_runtime.cli show <run-id>
PYTHONPATH=plugins/claude-code-runtime python -m claude_code_runtime.cli run --tier T0 --brief 'Plan only.' --run-id dry-run-plan
```

`status`, `list`, `show`, and default `run` dry-runs are no-state/read-only planning paths. They do not create `$HERMES_HOME/state/claude-code-runtime` or run directories. Run ids must match `[A-Za-z0-9_.-]+` and must not be `.` or `..`.

Explicit execution is gated and intended for fake-runner tests unless a human separately authorizes real Claude Code quota use:

```bash
PYTHONPATH=plugins/claude-code-runtime python -m claude_code_runtime.cli run \
  --tier T1 \
  --brief 'Review the curated packet.' \
  --run-id cli-fake-run \
  --input-artifact /path/to/packet.md \
  --claude-bin /path/to/fake-claude \
  --execute \
  --live-enabled \
  --yes
```

A real Claude Code run would require the same explicit `--execute --live-enabled --yes` gate and a real `--claude-bin`; do not run that in validation unless quota spend has been approved.

## Local validation

From the repository root:

```bash
pytest plugins/claude-code-runtime/tests -q
python3 -m compileall -q plugins/claude-code-runtime
PYTHONPATH=plugins/claude-code-runtime python -m claude_code_runtime.cli status
PYTHONPATH=plugins/claude-code-runtime HERMES_HOME=$(mktemp -d) python -m claude_code_runtime.cli list
```

Repository-managed install/dev-link checks should be used for adoption validation. Do not create ad hoc symlinks, enable the plugin in the default profile, or restart the gateway as part of this phase.

## Deferred scope

The following remain out of scope until a separate design/review gate:

- T2 isolated drafter workflow;
- T3 proposal/mutation workflow;
- broad native Claude tools such as `Bash`, `Read`, `Glob`, or `Grep`;
- generic Hermes tool proxying;
- default-profile plugin enablement, gateway restart, push/merge/deploy/publish, or external actions.
