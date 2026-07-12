# Archived: moved to `hermegeddon/hermes-claude-code`

This standalone repository is retired and preserved as a read-only historical source.

The maintained runtime now lives at:

- <https://github.com/hermegeddon/hermes-claude-code/tree/main/plugins/claude-code-runtime>
- migration guide: <https://github.com/hermegeddon/hermes-claude-code/blob/main/docs/migration.md>

## Install from the canonical repository

```bash
hermes plugins install hermegeddon/hermes-claude-code/plugins/claude-code-runtime
hermes plugins enable claude-code-runtime
```

Installation and enablement do not change the configured default model or grant live execution authority. The runtime remains dry-run/no-state by default; live execution requires its explicit runtime gates.

## Historical anchor

The canonical repository imported this standalone source at commit `e6fab67a68f7d7c4330bf5bdd95e814eaca25ca0` and records the reviewed D5 port and subsequent changes in its provenance manifests. Existing tags, commits, issues, and links here remain available for historical reference, but new fixes belong in the canonical runtime subtree.

## License

The runtime remains MIT-licensed; see [`LICENSE`](LICENSE).
