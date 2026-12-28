# Spec Size

A bundled, opt-in Spec Kit extension that runs as a mandatory `before_specify`
hook once installed. It assesses the size of a spec, shows one sizing report in
the main chat, and, when splitting is recommended, lets the user decide what to
specify. It does not wrap or replace the core specify command.

## Install

Requires Spec Kit `>=1.0.1` with `before_specify` hook support. The extension
ships with Spec Kit; no separate registry or download is required.

```bash
specify extension add spec-size
```

For local development, run from an initialized test project:

```bash
specify extension add /path/to/spec-kit/extensions/spec-size --dev
```

After editing the source, rerun with `--force` from the project you are testing
to refresh the installed extension and generated agent command.

```bash
specify extension add /path/to/spec-kit/extensions/spec-size --dev --force
```

## Behavior

```text
speckit.specify starts -> before_specify hook (spec-size)
    |
Assess user stories against the sizing rules (read-only)
    |
Publish the sizing report in main chat
    |
    +-- fits one PR ----------> hook ends; core specify continues with the user prompt
    |
    +-- consider splitting --> ask the user
          +-- Accept   -> short summary; save plan; core specify runs with slice 1 as the prompt
          +-- Save     -> short summary; save plan; stop (no spec created)
          +-- Continue -> short summary; core specify runs with the original prompt
    |
    +-- insufficient evidence --> ask the user
          +-- Continue -> short summary; core specify runs with the original prompt
          +-- Stop     -> short summary; stop (change the prompt and retry)
```

1. The hook reads the sizing rules and drafts a candidate spec in context only.
   If the command is invoked as a worker, it returns the complete assessment
   without asking questions. The calling main agent publishes the report,
   asks the decision question, and applies the choice.
2. The sizing report is posted in the main chat: user stories, architectural
   boundaries, split recommendation, and verdict. It is never placed in the
   question window.
3. For `fits one PR`, the hook ends and core specify continues unchanged.
4. For `consider splitting`, the user chooses:
   - **Accept** and start the first slice.
   - **Save** the split plan and stop.
   - **Continue** with the original scope.
   For `insufficient evidence` (no rule triggered, at least one unknown), the
   user chooses **Continue** with the original scope or **Stop** to change the
   prompt and try again.
5. After the choice, a three-bullet summary (verdict, split recommendation,
   choice) is posted in the main chat, then the choice is applied.
6. Whatever the outcome, the last message of the run includes a
   `## Sizing recap` (the report, plus the summary when a decision was made).
   Chat clients collapse earlier messages once tools run, so this keeps the
   sizing output visible. When core ran, the recap comes first, followed by
   core's complete, unchanged completion reply, including its clarify/plan
   guidance. Sizing does not select the next command or treat a passing
   checklist as a reason to skip clarification.

Accept and Save write the original user prompt, preserved verbatim without
any changes, followed by the ordered slice prompts to
`.specify/spec-sizing-split-plans/<short-name>.md`. The original prompt is kept
for reference only; Accept still passes only slice 1 to core.
Saved slice prompts use the active integration's specify invocation; a plan
saved before switching integrations keeps the earlier one.
Before saving, the agent checks that the destination is inside the project and
has no symlinks or junctions in its path. An unsafe destination stops the run
without writing or starting core.
Save ends the invocation and creates no spec; its final message is the recap
plus the saved plan link. After control passes to core, core owns the rest of
the workflow; sizing's read-only and stop restrictions do not apply to core.
Accept changes only the feature description to slice 1; all core stages and
completion behavior remain intact. If assessment or plan validation fails,
the hook reports the error and stops.

The hook is mandatory (`optional: false`). Decisions are agent instructions in
the session, not a machine-enforced stage runner.

## Hook order

Spec Size must be listed first under `hooks.before_specify` in
`.specify/extensions.yml`. Core commands run hooks in that listed order, and the
hook's `priority: 1` does not change it. If a branch-creating hook such as Git's
runs first, the branch already exists, named from the original prompt, when you
choose Save, Stop, or Accept.

If Git was installed before Spec Size, reinstall it to move it after sizing.
Your Git extension config is kept:

```bash
specify extension add git --force
```

Installing, updating, or force-reinstalling Spec Size moves its hook to the end
again, so repeat this afterwards. For other extensions, move the `spec-size`
entry to the top of `hooks.before_specify`.

## Sizing policy

Sizing measures reviewability, not lines of code.

| Rule | Split trigger |
| --- | --- |
| `COH001` | Story cohesion below `0.75` |
| `SIZ001` | 9+ stories and cohesion below `0.75` |
| `SIZ002` | More than 30 scenarios and a story with more than 6 |
| `ARC001` | At least 4 architectural areas and 2 deployable services |
| `ARC002` | Migration or critical risk across at least 2 deployable services |

Advisories never trigger splitting. Every proposed slice must itself be
`fits one PR`. See [the policy](./policy/sizing-rules.md), the
[assessment procedure](./checks/assess.md), and the
[hook flow](./commands/assess.md).

## Command and packaging

`speckit.spec-size.assess` is registered as the `before_specify` hook and can
also be run directly with a feature description. A direct run publishes the
report and does not start core specify.

The package installs under `.specify/extensions/spec-size/` and bundles its
command, policy, and assessment procedure. It provides no core command override.

To uninstall the extension and remove its hook and generated command:

```bash
specify extension remove spec-size
```

## Migrate from the preset or legacy extension

Remove the old `spec-size` preset and, if installed, the retired `spec-sizing`
extension before installing this extension. Otherwise duplicate assessments and
conflicting decisions can occur.

```bash
specify preset remove spec-size
# Only if the retired extension is installed:
specify extension remove spec-sizing
specify extension add spec-size
```

Existing specifications and saved split plans are not migrated or deleted. See
the [changelog](./docs/CHANGELOG.md) for release history.
