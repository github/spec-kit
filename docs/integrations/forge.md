# Forge

Install [Forge](https://forgecode.dev/) before setup.
The integration key is `forge`.

## Multi-Install Safety

This integration is not declared multi-install safe. See the
[shared multi-install rules](cli.md#can-i-install-multiple-integrations-in-the-same-project).

## Setup

```bash
specify init my-project --integration forge
```

For an existing Spec Kit project, use `specify integration install forge`.
See [integration management](cli.md) for activation, upgrades, and removal.

## Installed Commands

Markdown commands are installed under `.forge/commands/`, using hyphenated
filenames such as `speckit-specify.md`.
Invoke them in the agent's chat as `/speckit-specify` or
`/speckit-bug-assess` for the installed bug extension, not dotted commands.

Projects set up when core commands had dotted filenames, such as
`speckit.specify.md`, are renamed by `specify integration upgrade forge`. The
upgrade stops if a hyphenated file already exists that Spec Kit did not generate
or that was edited; move the file or use `--force` to overwrite it.
`specify init --here --force` stops until that upgrade has run.

Forge templates use `{{parameters}}` for arguments. Spec Kit strips incompatible
`handoffs` frontmatter during core setup.

## Workflow Dispatch

Workflow steps use `forge -p <prompt>`. The adapter does not forward a configured
`model` or add a structured-output flag. Select the model in Forge's own
configuration, for example with `forge config set model`.
There are no integration-specific setup options.
