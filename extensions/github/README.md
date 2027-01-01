# GitHub Integration Extension

This bundled, **opt-in** extension is the home for Spec Kit's GitHub *platform* functionality. Choose between task-level and delivery-milestone tracking for each feature.

> NOTE: `git` and `github` are deliberately separate domains. The [`git` extension](https://github.com/github/spec-kit/blob/main/extensions/git/README.md) owns local version-control workflow (feature branches, commits, remote detection); this extension owns interactions with the GitHub platform itself.

## Why an extension?

Creating GitHub issues is provider-specific project management, not part of the provider-neutral Spec-Driven Development lifecycle. Keeping it in a dedicated, opt-in extension lets users:

- **Choose whether to install it at all** — `specify init` does **not** install it.
- **Use a different issue tracker** without having to work around a GitHub-specific core command.
- **Depend on a stable, namespaced command** from other extensions.

## Installation

From the root of an initialized Spec Kit project:

```bash
specify extension add github
```

The `generic` (bring your own agent) integration registers this command under
its configured `--commands-dir` in both commands and skills layouts. Installing
`github` creates `speckit.github.taskstoissues.md` in commands mode or
`speckit-github-taskstoissues/SKILL.md` in skills mode. See
[integration-specific options](https://github.github.io/spec-kit/integrations/cli.html#integration-specific-options).

## Removal

```bash
specify extension remove github
```

## Commands

| Command                        | Description                                                          |
| ------------------------------ | -------------------------------------------------------------------- |
| `speckit.github.taskstoissues` | Convert tasks from `tasks.md` into dependency-ordered GitHub issues. |
| `speckit.github.milestonestoissues` | Preview and publish an epic and one GitHub issue per delivery milestone. |

> NOTE: The command ID above is canonical. Invoke it using the syntax for your integration: `/speckit.github.taskstoissues` for dot-command integrations; `/speckit-github-taskstoissues` for slash-hyphen integrations (including Forge and Cline); `$speckit-github-taskstoissues` for Codex, ZCode, or Command Code in skills mode; or `/skill:speckit-github-taskstoissues` for Kimi.

### What the command does

1. Resolves the active feature and loads its `tasks.md` (via this extension's own `resolve-tasks` script — see [Scripts](#scripts)).
2. Reads the Git remote and **stops unless it points at GitHub**.
3. Lists existing repository issues — open *and* closed — and matches their titles against the task IDs in `tasks.md` (`\bT\d{3,}\b`, so four-digit and longer IDs are handled).
4. Asks for confirmation when a task ID only matches issues opened by someone other than the signed-in user, a repository owner, a member, or a collaborator. If the match is left unresolved, that task stays pending.
5. Creates issues titled `T001: <description>` for unmatched tasks and any pending tasks the user explicitly confirms should have a separate issue, in the repository identified by the remote.

## Delivery milestones

Use `speckit.github.milestonestoissues` when GitHub issues track outcomes that
span several tasks. It is an opt-in command in this extension. Delivery
milestones are mapped to issues, without creating native GitHub Milestones.
The command uses Git, Python 3.11+, and an authenticated GitHub CLI with
`gh api --paginate --slurp` support and issue access to the GitHub.com origin.
The task-per-issue command continues to use the GitHub MCP server.
Install a compatible `specify` executable on PATH for the agent to invoke.
Running `uvx` once does not install a persistent executable; use a persistent
installation such as `uv tool install` before running the agent command.

The command proposes or validates the versioned `tracking.md` alongside the
active feature artifacts. Preserve its lowercase milestone IDs to keep issue
identity stable. The ID `tracking` is reserved for the document title. Requirements accept
defined IDs such as `FR-001` or GitHub
heading fragments such as `#user-scenarios--testing`. Design references use
heading fragments in `plan.md`. Task references accept explicit IDs or
inclusive ranges such as `T001..T004` in document order. Use comma-separated
lists. The same task may appear in only one milestone.

Commit the map and referenced artifacts and push your named branch to
`origin` before previewing. The remote branch must point at the commit being
previewed. Evidence links and tracking-map links use the validated commit SHA, so they
remain valid after the feature branch is deleted. Those links show the map as
it existed at preview time. Epic and milestone issues also link to the current
map on the repository default branch; that link works once the updated map is
committed and reaches that branch. For reused issues the preview flags missing links
for the user to reconcile; it does not edit existing issue bodies.

Review the proposed epic and delivery issues and confirm before publishing.
The preview shows existing issue content for reuses. Matches are scoped by
the feature path from the Git worktree root and the milestone ID. Open and
closed matches are eligible when authored by the authenticated user, a repo
owner or collaborator, or a member of its owning organization. Matches from
other authors are listed for review and cannot supply tracking URLs.

GitHub's returned URLs are saved to the local map. If publishing stops
partway, preview again to discover the issues already created. Each external
command times out after 60 seconds; output exceeding 16 MiB is rejected to
bound local resource use. Repositories whose issue responses exceed that limit cannot publish through
this command until bounded pagination is supported. If the local map
was only partially written or changed concurrently, preserve it and the original
map in the reported `.tracking-recovery-*` directory and reconcile them manually
before retrying. Correct a
stale or mismatched URL in the map before retrying. A local publish lock
in the Git directory prevents overlapping previews and publishes and is released
when the process exits, including after forced termination. If an older version
left a `.tracking-publish.lock` directory in the feature, confirm no older
process is running before removing that directory and retrying. Coordinate publishing
across separate checkouts of the same feature.

Choose one tracking command per feature. Legacy task issues lack feature
identity, so a matching legacy task title from a trusted author can block
milestone publishing until the ambiguity is resolved. Matches from other
authors are visible in the preview without blocking it. If a planned new
issue exceeds GitHub's body limit, split its mapping before publishing. Use `spec.md` for requirements and acceptance
criteria, `plan.md` for design, `tasks.md` for implementation state, and issue
threads for blockers, PR links, and acceptance evidence. Link implementation
PRs to the delivery issue and list the task IDs they cover. Task completion
and issue closure do not update one another.

## Hooks

This extension consumes the existing `before_taskstoissues` and `after_taskstoissues` hook points, which are read from `.specify/extensions.yml` at run time. The hook keys are unchanged from the core command, so hooks registered by other extensions — for example the `git` extension's auto-commit hooks — keep firing exactly as before.

## Requirements

- Spec Kit **1.5.2.dev0 or newer**, built with the milestone command and filesystem APIs; development version numbers alone do not guarantee that a build includes this feature.
- A Git remote pointing at GitHub.
- The **GitHub MCP server** available to your coding agent, providing the `get_me`, `list_issues`, and `issue_write` tools.

> NOTE: Agents without MCP support (for example the Pi Coding Agent out of the box) cannot run this command as intended.

## Scripts

The extension ships its own feature-resolution script in all three supported runtimes, so it is self-contained and does not reach into core:

| Runtime    | Script                                   |
| ---------- | ---------------------------------------- |
| Bash       | `scripts/bash/resolve-tasks.sh`          |
| PowerShell | `scripts/powershell/resolve-tasks.ps1`   |
| Python     | `scripts/python/resolve_tasks.py`        |

Once installed they live under `.specify/extensions/github/scripts/`. The script is a trimmed twin of core's `check-prerequisites`: it resolves the project root and active feature directory, requires `plan.md` and `tasks.md`, and reports the design docs alongside them. `spec.md` stays optional. By default, a `SPECIFY_FEATURE_DIRECTORY` override is persisted to `.specify/feature.json` so a later run without the variable resolves to the same feature. When `SPECIFY_FEATURE_NO_PERSIST=1` or `true`, the override still selects the feature for this run, but the script does not create or modify `feature.json`.

Prerequisite errors name the Spec Kit command without assuming an integration's invocation syntax. Use the syntax described under [Commands](#commands) for your integration.

## Migrating from the core `taskstoissues` command

**Breaking change:** the core command has been removed. Integration upgrades
delete old manifest-tracked `taskstoissues` command and skill files, rather than
replacing them with an updated prompt. Back up customized legacy and extension
command or skill files outside the generated directories **before** upgrading;
forcing the upgrade with `--force` also authorizes deletion of customized legacy
files. Reapply customizations only after the migration steps below, because the
upgrade can overwrite generated extension files. Installing this extension does
not restore the old invocation or provide a compatibility alias.

For existing projects, upgrading the CLI alone does not refresh the generated
core command files. After upgrading the CLI, run this from the project root:

```bash
specify integration upgrade <integration>
```

Replace `<integration>` with the installed integration key, or omit it to upgrade
the default integration. Repeat for each installed integration. If locally
modified files block the upgrade, back them up before deciding whether to
delete the legacy files with `--force`. See
[Upgrade an Integration](https://github.github.io/spec-kit/integrations/cli.html#upgrade-an-integration).

Then install the extension, **skipping this step if `github` is already
installed**, and use the namespaced command instead:

```bash
specify extension add github
```

If `github` is already installed but disabled, run `specify extension enable github`
followed by `specify integration use <integration>` to register its commands,
even when that integration is already the default.

An already-installed, enabled extension is re-registered when upgrading the
default integration only. Before using the replacement in a non-default
integration, run `specify integration use <integration>` to select it and register
the extension there. After upgrading, installing if needed, and selecting the
integration, reapply customizations from your separate backup to the namespaced
extension command.

The `generic` integration supports this migration in both commands and skills
layouts under its configured `--commands-dir`.

| Core command              | Recommended extension command     |
| ------------------------- | --------------------------------- |
| `/speckit.taskstoissues`  | `/speckit.github.taskstoissues`   |

Conversion behavior is unchanged: the same feature resolution, the same `plan.md` and `tasks.md` prerequisites, the same remote validation, the same deduplication across open and closed issues, the same issue titles, and the same hook contract. This extension does **not** register `speckit.taskstoissues` as an alias.

### Presets and dependent extensions

Audit references to `speckit.taskstoissues`
in presets, extension prompts, workflow steps, handoffs, hook `command` bindings,
and project automation.
For GitHub issue conversion, use the canonical `speckit.github.taskstoissues`
command ID and render it with the agent-specific syntax under [Commands](#commands).
Replace `__SPECKIT_COMMAND_TASKSTOISSUES__` cross-command references with
`__SPECKIT_COMMAND_GITHUB_TASKSTOISSUES__` where template rendering is supported.
Document `specify extension add github` as a setup prerequisite.

Keep the `before_taskstoissues` and `after_taskstoissues` event keys unchanged;
the extension still consumes them. Update a hook's `command` binding only if it
invokes the removed `speckit.taskstoissues` command, not merely because the hook
uses one of those event keys.

If an extension proposal or external dependency declaration uses
`requires.commands: [speckit.taskstoissues]`, update its target to
`speckit.github.taskstoissues`. `requires.commands` is not an enforced dependency
field in the current extension manifest API, so do not rely on that declaration
to install or check the GitHub extension. Follow the supported requirements in
the [extension API reference](https://github.github.io/spec-kit/extensions/api.html#extension-manifest).

Preset command overrides are separate from command references: an override of
`speckit.taskstoissues` does not automatically customize the namespaced GitHub
command. Review and port any needed customization, then verify the installed
command in a sample project before retiring the old override. A preset that
uses another issue tracker should retain its own provider-specific workflow
rather than redirecting it to the GitHub command.
