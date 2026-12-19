# Junie

Install [Junie](https://junie.jetbrains.com/) before setup.
The integration key is `junie`; Specify checks for its CLI.

## Multi-Install Safety

This integration is declared multi-install safe. See the
[shared multi-install rules](cli.md#can-i-install-multiple-integrations-in-the-same-project).

## Setup

```bash
specify init my-project --integration junie
```

For an existing Spec Kit project, use `specify integration install junie`.
See [integration management](cli.md) for activation, upgrades, and removal.

## Installed Commands

Markdown commands are installed under `.junie/commands/`, using hyphenated
filenames such as `speckit-specify.md`.
Invoke them in Junie's chat as `/speckit-specify` or
`/speckit-bug-assess` for the installed bug extension, not dotted commands.
Each hook-output instruction in an installed command receives the
dot-to-hyphen note independently, and unrelated `"replace dots"` prose
elsewhere in the command does not suppress it.

Handoff references and extension/preset command content are also normalized to
hyphenated names.

Commands that accept free-text input use Junie's `$prompt` placeholder with
`allowPromptArgument: true` in the installed command frontmatter. Specify
adapts `$ARGUMENTS` in core, extension, and preset commands during installation.
For example, enter this in Junie's chat to pass a feature description:

```text
/speckit-specify Add a search field to the dashboard
```

## Workflow Dispatch

Workflow steps use `junie --task <prompt>`, with `--model` when configured and
`--output-format json` when structured output is requested.
There are no integration-specific setup options.
