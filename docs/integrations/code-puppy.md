# Code Puppy

Install [Code Puppy](https://github.com/mpfaffenberger/code_puppy) before setup,
for example with `uv tool install code-puppy`.
The integration key is `code-puppy`. The default layout targets Code Puppy 1.0
and newer; the [commands layout](#commands-layout) supports earlier releases.
Check the installed release with `code-puppy --version`.

## Multi-Install Safety

This integration is not declared multi-install safe: its skills directory is
shared with Codex and Zed, and its commands directory with Amp. See the
[shared multi-install rules](cli.md#can-i-install-multiple-integrations-in-the-same-project).

## Setup

```bash
specify init my-project --integration code-puppy
```

For an existing Spec Kit project, use `specify integration install code-puppy`.
See [integration management](cli.md) for activation, upgrades, and removal.

## Default Skills Layout

Code Puppy 1.0 and newer load skills installed as
`.agents/skills/speckit-<command>/SKILL.md`. Invoke them in Code Puppy's chat,
for example `/speckit-specify` or `/speckit-bug-assess` for the installed bug
extension. Code Puppy replaces `$ARGUMENTS` with the text typed after the
command.

Code Puppy 1.0 does not load project skills on Windows, so these commands are
not available there. [Workflow dispatch](#workflow-dispatch) does not depend on
them.

## Commands Layout

Code Puppy releases before 1.0, including distributions built on them, read
Markdown commands from `.agents/commands` instead of skills. Select that layout
with:

```bash
specify init my-project --integration code-puppy --integration-options="--commands"
```

Commands are installed as `.agents/commands/speckit.<command>.md` and invoked
as `/speckit.specify`. These releases do not substitute `$ARGUMENTS`; they
append the text typed after the command to the end of its prompt, so Spec Kit
renders a note that points there instead.

`--skills` and `--commands` are mutually exclusive. Without either flag, an
existing installation keeps the layout recorded in its Code Puppy manifest.
After upgrading Code Puppy to 1.0, migrate an installation to skills with:

```bash
specify integration upgrade code-puppy --integration-options="--skills"
```

The upgrade removes the old command files. If preset overrides are installed,
the layout change is rejected; remove the presets, migrate, then reinstall them.

## Workflow Dispatch

Workflow steps use `code-puppy -p <prompt>`, with `--model` when configured.
Code Puppy has no structured-output flag, so Spec Kit does not request JSON
output. Headless runs need a configured model or a saved default model.

In the default skills layout, the prompt is the installed skill rendered the
way Code Puppy 1.0 renders `/speckit-<command>`: a heading, the skill
directory, and the body with `$ARGUMENTS` replaced. Code Puppy 1.0 does not
expand commands in a `-p` prompt, and loads no project skills on Windows. If
the skill cannot be read, Spec Kit sends `/speckit-<command>` instead.

In the commands layout, Code Puppy runs a `/speckit.<command>` prompt as that
command.

No one can approve a tool call in a headless run, so Code Puppy 1.0 denies the
calls that would ask. Keep `/permissions full`, the default, for workflow runs.
