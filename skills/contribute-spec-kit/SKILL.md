---
name: contribute-spec-kit
description: Contribute to the github/spec-kit repository accurately. Use when changing Specify CLI code, integrations, MCP tools, workflow steps, templates, extensions, presets, docs, tests, or opening a Spec Kit PR. Follow AGENTS.md, design docs, and CONTRIBUTING evidence and disclosure rules.
argument-hint: 'Area to change (CLI, MCP, integration, workflow step, docs, tests)'
---

# Contribute to Spec Kit

Work from a clone of [github/spec-kit](https://github.com/github/spec-kit). Read
[CONTRIBUTING.md](../../CONTRIBUTING.md) and [AGENTS.md](../../AGENTS.md) before
editing. Large CLI or repository-wide changes need prior maintainer agreement or
the PR may be closed.

## Orient before coding

| Change type | Read first |
| --- | --- |
| CLI commands | `design/shared.md`, `design/cli.md` |
| MCP tools | `design/shared.md`, `design/mcp.md` |
| Agent integrations | `design/integration.md` |
| Workflow step types | `design/workflow-step.md` |
| Broader orientation | `DEVELOPMENT.md`, `docs/` |

Do not put command semantics in Typer handlers or MCP protocol framing. Shared
operations own validation and side effects; CLI and MCP are adapters.

## Local environment and tests

Use **this checkout's** virtualenv so tests do not import another worktree's
editable install:

```bash
uv sync --extra test
.venv/bin/specify --help
.venv/bin/python -m pytest tests -q
```

On Windows PowerShell use `.\.venv\Scripts\...`. Start with focused tests; run
the full suite when the change needs broader coverage. Agent wiring changes
should include:

```bash
.venv/bin/python -m pytest tests/test_agent_config_consistency.py -q
```

Deterministic behavior changes need positive and negative tests. Bug fixes need
a regression that fails before and passes after. PowerShell must target Windows
PowerShell 5.1 with parity to Bash/Python where applicable.

## Branch, scope, and evidence

- Branch: `<type>/<issue-number>-<short-slug>` or `<type>/<short-slug>` for
  PR-only work (`feat/`, `fix/`, `docs/`, `community/`, `chore/`).
- One concern per PR. Integration PRs that need shared-runtime changes must
  land prerequisite shared PRs first (`CONTRIBUTING.md` integration rules).
- Community catalog entries go through submission issues — do not edit
  `extensions/catalog.community.json` (or preset/bundle/step community
  catalogs) directly in a PR.
- Carry evidence: reproduction or linked report, regression test when fixing
  deterministic behavior, and clear scope.

## Agent-authored activity

If any AI tooling helps, disclose it in the PR (agent/tool, model, settings or
mode, extent). Agent-authored commits need an `Assisted-by:` trailer per
`CONTRIBUTING.md`. Check the filing account's open PR count before opening
another agent-authored PR.

## After the change

1. Update user-facing docs (`README.md`, `docs/`, `spec-driven.md`) when behavior
   changes.
2. Run lint/format checks that apply to touched files (repo `lint.yml`: Ruff,
   markdownlint for listed docs, ShellCheck for shell).
3. For slash-command or workflow UX changes, manually exercise the relevant
   `specify init` + agent skills path described in CONTRIBUTING.

Do not use this skill for end-user Spec Kit project work; use `spec-kit`
instead.
