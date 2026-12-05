# Antigravity

Install [Antigravity](https://antigravity.google/) before setup.
The integration key is `agy`. The skills layout requires Antigravity CLI
v1.0.0 or newer, or Antigravity IDE v2.0.0 or newer.

## Multi-Install Safety

This integration is not declared multi-install safe. See the
[shared multi-install rules](cli.md#can-i-install-multiple-integrations-in-the-same-project).

## Setup

```bash
specify init my-project --integration agy
```

For an existing Spec Kit project, use `specify integration install agy`.
See [integration management](cli.md) for activation, upgrades, and removal.

## Installed Skills

Skills are installed as `.agents/skills/speckit-<command>/SKILL.md`.
Invoke them in the agent's chat, for example `/speckit-specify` or
`/speckit-bug-assess` for the installed bug extension.
This directory is shared with other integrations, so do not assume their
generated skills can coexist without overlap.

## Runtime Events and Additional Context

Antigravity supports the `session_start` runtime event. Spec Kit installs its
handler in the reserved `__speckit_event__` definition in `.agents/hooks.json`;
other named definitions remain user-owned. Its dispatcher is `.specify/events.py`.
See [runtime events](cli.md#runtime-events) for overrides and disabling events.

Command steps can use [additional context](../workflow-steps/types.md#additional-context-for-command-steps)
when events are enabled and current hooks are installed. Antigravity must be
installed and authenticated, and it must load the workspace hook and fire
`SessionStart`. In a Linux probe of agy 1.5.20's default configuration, no
trust approval was observed and the dangerous permissions flag was not needed.
Other trust or managed settings were not tested. Hook errors and timeouts in
that probe failed open silently: the CLI exited 0 with no terminal error, and
diagnostics appeared only in agy's CLI log. A successful exit therefore does
not prove context was delivered. Windows hook execution and shell quoting are
unverified.

Spec Kit does not read or write `.agents/hooks.json` through a symlink, so
`init`, `integration install`, `integration switch`, and `integration upgrade` fail when that file is
a symlink.

## Headless Permissions

Automatic tool approval is disabled by default. In headless non-interactive
runs, explicitly enable `--dangerously-skip-permissions` by setting
`SPECKIT_AGY_ALLOW_ALL_TOOLS=1` or
`SPECKIT_INTEGRATION_AGY_ALLOW_ALL_TOOLS=1` only if you intend to authorize
tool actions without interactive approval.

## Workflow Dispatch

Workflow steps use `agy --print <prompt>`. Spec Kit supplies `--add-dir`
with the project root so skills remain discoverable, forwards a configured
`--model`, and requests `--output-format json` for structured output.
There are no integration-specific setup options.
