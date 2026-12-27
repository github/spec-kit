# AtomCode

Install [AtomCode](https://github.com/atomgit-atomcode/atomcode#installation) before setup.
The integration key is `atomcode`.

## Multi-Install Safety

This integration is declared multi-install safe. See the
[shared multi-install rules](cli.md#can-i-install-multiple-integrations-in-the-same-project).

## Setup

```bash
specify init my-project --integration atomcode
```

For an existing Spec Kit project, use `specify integration install atomcode`.
See [integration management](cli.md) for activation, upgrades, and removal.

## Installed Skills

Skills are installed as `.atomcode/skills/speckit-<command>/SKILL.md`.
Invoke them in the agent's chat, for example `/speckit-specify` or
`/speckit-bug-assess` for the installed bug extension.

AtomCode also reads `.claude/skills` and `.agents/skills`. When a skill of the
same name exists in several of these directories, the copy in
`.atomcode/skills` is used.

The optional `--integration-options="--skills"` flag restates the default;
this integration always scaffolds skills.

## Workflow Dispatch

Workflow steps use `atomcode --prompt=<prompt>`, forward a configured
`--model`, and use `--output-format jsonl` when structured output is requested.
AtomCode does not expand `/speckit-<command>` in this mode: the model reads the
name and loads the skill with its `use_skill` tool.

## Headless Permissions

In this mode AtomCode runs shell commands and edits project files without
asking, even without a permission-bypass flag. To block specific commands, add
`deny` rules to `~/.atomcode/settings.json`; they also apply to workflow steps.
AtomCode runs background commands with a separate tool, `bash_start`, which
needs its own rule:

```json
{ "permissions": { "deny": ["Bash(rm:*)", "bash_start(rm:*)"] } }
```

Use `SPECKIT_INTEGRATION_ATOMCODE_EXTRA_ARGS` to pass other AtomCode flags.

## Agent Context

The opt-in `agent-context` extension writes to `AGENTS.md` for this
integration. AtomCode loads only one project instruction file per directory,
and `.atomcode.md` and `ATOMCODE.md` come before `AGENTS.md`. If your project
has one of those, set it as `context_file` in the extension's configuration.
