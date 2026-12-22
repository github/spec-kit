# Pi Coding Agent

Install [Pi Coding Agent](https://pi.dev) before setup.
The integration key is `pi`.

## Multi-Install Safety

This integration is declared multi-install safe. See the
[shared multi-install rules](cli.md#can-i-install-multiple-integrations-in-the-same-project).

## Setup

```bash
specify init my-project --integration pi
```

For an existing Spec Kit project, use `specify integration install pi`.
See [integration management](cli.md) for activation, upgrades, and removal.

## Installed Prompts

Markdown prompts are installed under `.pi/prompts/`.
Invoke them in the agent's chat using dotted notation, for example
`/speckit.specify` or `/speckit.bug.assess` for the installed bug extension.

## Runtime Events and Additional Context

Pi supports Spec Kit's `session_start` event. Spec Kit installs the owned
`.pi/extensions/speckit-events.ts` extension and the shared
`.specify/events.py` dispatcher. Handlers run on the first `before_agent_start`
for each session; their output is cached, including an empty result, and
projected onto the system prompt on that run and later runs. Only session
metadata is sent to the dispatcher, not the full system prompt. After
compaction the cached context is projected again rather than rerunning the handlers. A native
`session_start` invalidates the cache; session shutdown clears it. Handler
failures are reported on stderr and do not prevent other handlers from running.
Later Pi extensions can replace the resulting system prompt.

Pi only supports unfiltered or wildcard `session_start` matchers (absent, `""`,
or `"*"`). Restrictive matchers—including those on extension-provided
handlers—are rejected during setup (`init`, `integration install`,
`integration upgrade`, `integration switch`) and during event refresh
(extension add, remove, enable, or disable).

Project trust is required to load both `.pi/extensions` and `.pi/prompts`.
Use saved project trust, `defaultProjectTrust`, or Pi's `--approve` for a run.
Untrusted non-interactive runs (including `--no-approve`) silently skip project
extensions and prompts and can exit 0 without delivering context. Extension
errors are reported on stderr, but a run can still exit 0 without the context.
During `specify` workflow dispatch, Spec Kit supplies its own Python
interpreter via `SPECKIT_PI_PYTHON` (without executing repository-local `.venv`
binaries before Pi's project trust gate), so `.specify/events.py` can deliver
`additional_context` even when no Python is on `PATH`. Interactive Pi runs
outside `specify` require a runnable Python interpreter in the project `.venv`
or on `PATH`. Spec Kit does not add
`--approve`; authentication and model availability are also prerequisites. Pi
event delivery on Windows has not been verified. See
[additional context](../workflow-steps/types.md#additional-context-for-command-steps).

Spec Kit does not write its extension through a symlinked `.pi/extensions`
directory, so `init`, `integration install`, `integration switch`, and `integration upgrade` fail
there with events enabled. Use `--integration-options="--events false"` to opt
out of events, disabling `additional_context` delivery and extension event
hooks for Pi. If the Pi manifest already owns an existing
`.pi/extensions/speckit-events.ts` behind the symlinked directory, move that
owned target aside first—disabling events still refuses to delete an owned file
through a symlinked directory.

## Workflow Dispatch and Tooling

Workflow steps use `pi -p <prompt>`, with `--model` when configured and
`--mode json` (JSONL events), not `--output-format`, when structured output is
requested.
There are no integration-specific setup options.

This integration scaffolds prompt files; it does not install or configure MCP
servers. Commands requiring GitHub tools need that tooling configured in Pi
separately. See
[Pi extensions](https://github.com/badlogic/pi-mono/tree/main/packages/coding-agent#extensions).
