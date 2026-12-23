# dev-platform for Claude Code

Two skills over the `dev-platform` CLI, which must be on `PATH`:

| Skill | Runs |
|---|---|
| `/dev-platform:explain` | `dev-platform explain --json`: which checks a change owes, and why. Executes no check |
| `/dev-platform:check` | `dev-platform check --json`: runs them and reports the result |

```sh
claude plugin marketplace add syncom-systems/dev-platform
claude plugin install dev-platform@dev-platform
```

The plugin adds no hook, no permission and no rule of its own. Enforcement is the CLI's, in git hooks and required CI
checks ([ADR 0007](../../docs/adr/0007-agent-independence.md)). The project's pinned release decides what runs, whatever
version of this plugin is installed.
