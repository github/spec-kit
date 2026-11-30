---
name: spec-kit
description: Use GitHub Spec Kit and the Specify CLI for Spec-Driven Development, bug fixing, idea assessment, extensions, presets, workflows, bundles, and the experimental specify mcp server. Use when the user mentions Spec Kit, specify init, /speckit-* skills, SDD, or wants structured agent workflows.
argument-hint: 'Spec Kit task such as init, SDD, bug fix, assess, extension, or MCP'
---

# Spec Kit

Spec Kit is an open source toolkit that gives AI coding agents structured
processes, reusable templates, and documented outcomes. The CLI entry point is
`specify` (`specify-cli` on PyPI). Docs:
[github.github.io/spec-kit](https://github.github.io/spec-kit/). Source:
[github/spec-kit](https://github.com/github/spec-kit).

Prefer published docs and this repository over inventing workflow steps.

## Prerequisites

- Python 3.11+
- [uv](https://docs.astral.sh/uv/) for installing the CLI
- A supported AI coding agent (see
  [integrations](https://github.github.io/spec-kit/integrations/index.html))

Install the CLI:

```bash
uv tool install specify-cli
specify --help
```

Pinned releases, other installers, CI, and air-gapped setups:
[Installation](https://github.github.io/spec-kit/installation.html).

## Start a project

```bash
specify init my-project --integration <agent-key>
cd my-project
```

Pick `<agent-key>` from the integrations catalog (for example `copilot`,
`claude`, `codex`). After init, run Spec Kit skills in the agent's chat, not in
the terminal. Invocation syntax differs by agent; see
[command invocation](https://github.github.io/spec-kit/integrations/cli.html#command-invocation).

For an existing codebase:
[Existing projects](https://github.github.io/spec-kit/how-to/existing-projects.html).

## Choose a process

These are independent entry points, not mandatory phases.

### Spec-Driven Development (ships in core)

Typical skill sequence (Copilot-style names; adapt per agent):

```text
/speckit-constitution ...
/speckit-specify ...
/speckit-plan ...
/speckit-tasks
/speckit-implement
/speckit-converge
```

Repeat implement and converge until convergence reports `Converged`.
Walkthrough:
[quickstart](https://github.github.io/spec-kit/quickstart.html). Command
reference:
[agentic SDD](https://github.github.io/spec-kit/reference/agentic-sdd.html).

### Bug fixing (bundled extension)

```bash
specify extension add bug
```

Then in the agent:

```text
/speckit-bug-assess "..." slug=<slug>
/speckit-bug-fix slug=<slug>
/speckit-bug-test slug=<slug>
```

Artifacts land under `.specify/bugs/<slug>/`. Final verdict: `verified`,
`partial`, or `failed`.

### Idea assessment (bundled extension)

```bash
specify extension add assess
```

Then intake → research → define → shape → decide. Artifacts under
`.specify/assessments/<slug>/`. Decision: `go`, `needs-clarification`, or
`kill`. A `go` software idea can hand off into `/speckit-specify`.

## Customize without replacing everything

| Need | Mechanism |
| --- | --- |
| Add commands, gates, or process hooks | Extension (`specify extension search` / `add`) |
| Adapt templates, terminology, standards | Preset (`specify preset search` / `add`) |
| Automate prompts, gates, shell tasks | Workflow (`specify workflow search` / `run`) |
| Curated multi-component setup | Bundle (`specify bundle search` / `add`) |

Catalog listings are not endorsements; review community source before install.
Private catalogs and auth:
[catalogs](https://github.github.io/spec-kit/overview/catalogs.html),
[authentication](https://github.github.io/spec-kit/reference/authentication.html).

## Experimental MCP server

`specify mcp` starts a **stdio-only** Model Context Protocol server. It is
experimental; tool inventory may change. Configure the host to launch
`specify mcp` (this plugin's `.mcp.json` does that when the plugin is installed
and `specify` is on `PATH`).

Exposed tools are local and read-only (version, artifact list/info, workflow
list, plus a narrow generic `version` runner). No mutations, installs, or
workflow execution. Details:
[MCP Server](https://github.github.io/spec-kit/overview/mcp.html).

## Accuracy rules for agents

1. Do not invent Spec Kit slash commands; use installed project skills and docs.
2. Run process skills one at a time and review artifacts before continuing.
3. Prefer `specify` catalog search over guessing community package names.
4. For upgrades, follow [Upgrade](https://github.github.io/spec-kit/upgrade.html);
   stop other processes using the same `uv tool` environment (including
   `specify mcp`) before upgrading.
5. When changing Spec Kit itself, use the `contribute-spec-kit` skill instead of
   this one.
