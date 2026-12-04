# Spec Kit - November 2026 Newsletter

This edition covers Spec Kit activity in November 2026 — a month that moved from **v1.2.6 through v1.4.5 in eleven releases**. The legacy `taskstoissues` command left core as optional lifecycle integrations expanded. Workflows gained project-installed filters, per-step reasoning and context settings, and a way to inspect the exact definition behind a run. File handling and cross-platform fixes made those capabilities more dependable. This month's community lead follows a request to make stale agent skills easier to detect, from filing to release in four days.

| **Spec Kit Core (Nov 2026)** | **Community & Content** | **SDD Ecosystem** |
| --- | --- | --- |
| Eleven releases, **v1.2.6–v1.4.5**. Workflows gained custom pipe filters, per-step reasoning and context settings, and run-scoped definitions. Core retired `taskstoissues` in favor of the GitHub extension. | Louis Esterhuizen traced a request for skill version metadata from a GitHub issue to v1.4.2 in **four days**. The tagged community catalog grew from **185 to 205 extension IDs**. | LogicStar reported that Spec Kit's `converge` caught a real defect in a same-ticket comparison and flagged planted drift in **6 of 6 runs** when invoked in a separate test. |

***

> **The Boundary Gets Real.** November's most visible product decision was not another command; it was removing one. With `taskstoissues` no longer in core, publishing tasks to GitHub belongs to the optional GitHub extension. At the same time, workflows gained the knobs that make them useful across different agents and tasks: reusable functions, per-step reasoning and context settings, and explicit strict-shell behavior. The result is a more capable toolkit with a clearer center of gravity — a durable SDD process, surrounded by components that teams can select and govern. The tradeoff is familiar: more composability means more things to inspect, pin, and recover when an operation fails. November's focus on file handling, integration rollback, and encoding compatibility is part of making that wider boundary dependable. Thank you to everyone building extensions, publishing workflows, reporting edge cases, and improving the shared documentation.

## Spec Kit Project Updates

### Releases Overview

**v1.2.6–v1.4.5** were published between November 2 and November 25, across eleven releases. The month crossed two minor-version boundaries: **v1.3.0** removed the deprecated core `taskstoissues` command, and **v1.4.0** brought project-installed workflow filters, handle-based file operations, and consistent HTTPS requirements for catalog sources. Subsequent releases refined integration behavior, preset handling, workflow resume, and encoding. Release notes are public on the [GitHub releases page](https://github.com/github/spec-kit/releases).

| Release | Published | A few public highlights |
| --- | --- | --- |
| [v1.2.6](https://github.com/github/spec-kit/releases/tag/v1.2.6) | Nov 2 | Run-scoped workflow definitions; opt-in strict shell execution; Droid `--no-model-invocation` option |
| [v1.3.0](https://github.com/github/spec-kit/releases/tag/v1.3.0) | Nov 3 | Removed core `taskstoissues`; added a Lark LALR expression grammar and Copilot `--no-model-invocation` option |
| [v1.3.1](https://github.com/github/spec-kit/releases/tag/v1.3.1) | Nov 5 | Rejected non-JSON constants in `from_json`; consolidated workflow and bundle documentation |
| [v1.3.2](https://github.com/github/spec-kit/releases/tag/v1.3.2) | Nov 6 | Added Python 3.15 to test and audit matrices; refreshed fallback integration manifest hashes on uninstall |
| [v1.3.3](https://github.com/github/spec-kit/releases/tag/v1.3.3) | Nov 9 | Per-step reasoning and context settings; preserved user files during preset removal |
| [v1.4.0](https://github.com/github/spec-kit/releases/tag/v1.4.0) | Nov 10 | Project-installed workflow pipe filters; handle-based file operations; HTTPS catalog sources |
| [v1.4.1](https://github.com/github/spec-kit/releases/tag/v1.4.1) | Nov 16 | Continued PowerShell path fixes; more catalog lifecycle and governance components |
| [v1.4.2](https://github.com/github/spec-kit/releases/tag/v1.4.2) | Nov 17 | Task-field constraints and drift analysis; version provenance in generated skills |
| [v1.4.3](https://github.com/github/spec-kit/releases/tag/v1.4.3) | Nov 19 | Extension-declared skill resources; bounded Markdown section replacement; rollback for incomplete built-in integration upgrades |
| [v1.4.4](https://github.com/github/spec-kit/releases/tag/v1.4.4) | Nov 23 | Integration upgrade exit status and workflow resume fixes; additional UTF-8 and FileHelper work |
| [v1.4.5](https://github.com/github/spec-kit/releases/tag/v1.4.5) | Nov 25 | BOM-aware extension command and bundler JSON parsing; UTF-8 script output; preservation of edited skill resources on integration switch |

### A Clearer Core and Extension Boundary

The v1.3.0 release removed the core `/speckit.taskstoissues` command and directs users to the **GitHub extension** for that behavior ([release notes](https://github.com/github/spec-kit/releases/tag/v1.3.0), [removal PR](https://github.com/github/spec-kit/pull/5053)). The core workflow still produces and validates artifacts; publishing tasks as GitHub issues remains opt-in. If you relied on the old command, see the [migration guide](https://github.com/github/spec-kit/blob/v1.4.5/extensions/github/README.md#migrating-from-the-core-taskstoissues-command) for installing the extension with `specify extension add github` and invoking the replacement, `speckit.github.taskstoissues`, in your integration's syntax.

The extension model also gained more lifecycle support through the public community catalog. November releases added **[GitHub Project Lifecycle Sync](https://github.com/github/spec-kit/pull/5265)**, **[Spec Kit for Azure DevOps](https://github.com/github/spec-kit/pull/5348)**, **[Jira lifecycle](https://github.com/github/spec-kit/pull/5438)**, and **[Multi-Repo Workspace Orchestration](https://github.com/github/spec-kit/pull/5436)**. These are community catalog entries, not core features. The [community extension directory](https://github.github.io/spec-kit/community/extensions.html) lists available components and their descriptions.

### Workflows Become More Tunable

November made workflows more adaptable without changing their role as explicit, inspectable process definitions. The v1.2.6 release added [`specify workflow definition`](https://github.com/github/spec-kit/pull/4912) to read the definition associated with a run and introduced [**opt-in strict shell execution**](https://github.com/github/spec-kit/pull/5181). The v1.3.0 release replaced ad hoc expression parsing with a [**Lark LALR grammar**](https://github.com/github/spec-kit/pull/5171), and v1.3.3 added [**per-step reasoning effort and context-size settings**](https://github.com/github/spec-kit/pull/5248).

The v1.4.0 release added [**project-installed custom pipe filters**](https://github.com/github/spec-kit/pull/5303) for workflow expressions and [mapped reasoning effort and context size for Copilot, Codex, and Claude Code](https://github.com/github/spec-kit/pull/5249). A workflow can now request more reasoning for a review step without applying the same setting to every step.

### File Safety, Recovery, and Cross-Platform Behavior

The [v1.4.0 release](https://github.com/github/spec-kit/releases/tag/v1.4.0) migrated reads, overwrites, and exclusive creation to handle-based operations and applied HTTPS requirements consistently to catalog sources. [v1.4.1](https://github.com/github/spec-kit/releases/tag/v1.4.1) followed with handle-based deletion. v1.4.3 added [rollback when a built-in integration upgrade or initialization fails before its manifest is committed](https://github.com/github/spec-kit/pull/5402), and [v1.4.4](https://github.com/github/spec-kit/releases/tag/v1.4.4) addressed integration upgrade exit status and atomic-write edge cases.

Several November fixes addressed the boundary between text formats and real-world files. Releases added UTF-8 handling across scripts, subprocess output, and PowerShell paths, plus BOM-aware parsing for extension commands and bundler JSON. The [equivalent preset frontmatter fix](https://github.com/github/spec-kit/pull/5568) merged after v1.4.5. That release also [preserves edited skill resources when switching integrations without force](https://github.com/github/spec-kit/pull/5495).

### Catalogs, Presets, and Reusable Practices

Public release notes show catalog activity across **extensions, presets, workflows, and bundles** during the month. Examples include the **Azure DevOps human-gated lifecycle extension and bundle**, **Jira lifecycle extension and workflow**, **OKR Bets extension and spec-section preset**, **Spec Review Layout preset**, **T-Shirt Sizing Gate**, and **Spec Status extension** ([v1.3.3](https://github.com/github/spec-kit/releases/tag/v1.3.3), [v1.4.0](https://github.com/github/spec-kit/releases/tag/v1.4.0), [v1.4.1](https://github.com/github/spec-kit/releases/tag/v1.4.1), [v1.4.2](https://github.com/github/spec-kit/releases/tag/v1.4.2), [v1.4.3](https://github.com/github/spec-kit/releases/tag/v1.4.3), [v1.4.4](https://github.com/github/spec-kit/releases/tag/v1.4.4)). A [Jira lifecycle bundle](https://github.com/github/spec-kit/pull/5540) was added after the last November release, on November 30.

The [community directory](https://github.github.io/spec-kit/community/extensions.html) is a place to discover reusable governance, workflow, and lifecycle practices. Maintainers check catalog entries for completeness and formatting, not the component code. Users must vet third-party components before installing or using them.

### Documentation and Developer Experience

Documentation work accompanied the feature releases. November included [consolidated guidance for extensions and presets](https://github.com/github/spec-kit/releases/tag/v1.3.0), [installation and setup clarifications](https://github.com/github/spec-kit/releases/tag/v1.3.2), [shared integration and workflow-step API documentation](https://github.com/github/spec-kit/pull/5296), and a [searchable community preset directory](https://github.com/github/spec-kit/pull/5461). The v1.3.2 release also added Python 3.15 to test and audit matrices; this reports test-matrix coverage, not a blanket compatibility guarantee for every platform or dependency.

## Community & Content

### From Community Request to Release: Skill Versioning

**Louis Esterhuizen** (DEV Community, November 17) explains why an updated CLI doesn't necessarily mean an agent is using updated skills: a project's integration record and the skill files already on disk can be out of step. He [filed a request on November 13](https://github.com/github/spec-kit/issues/5423), and [v1.4.2 shipped the change on November 17](https://github.com/github/spec-kit/releases/tag/v1.4.2). When the generating version is known, [newly generated skills record it](https://github.com/github/spec-kit/pull/5456): core skills record the Spec Kit version, and extension and preset skills record their component's version. That gives users and tools such as Esterhuizen's `skill-check` a way to identify stale core skills without guessing from the installed CLI version. [\[dev.to\]](https://dev.to/louis_esterhuizen_8aa8bb8/spec-kit-now-stamps-a-version-on-every-skill-it-generates-heres-why-that-matters-25oe)

### Public Guides and Field Reports

November's public guides asked two practical questions: how much of the process to run, and where to keep its outputs so other people can use them.

- **ZutCloud** (November 6) published a cross-platform guide covering installation on Windows, macOS, and Linux, script selection, and the sequence from project principles through implementation. It also distinguishes a shorter workflow for bounded changes from a fuller path for work intended to ship. [\[zutcloud.com\]](https://zutcloud.com/en/blog/articles/spec-kit-complete-guide-2026-windows-macos-linux/spec-kit-complete-guide-2026-windows-macos-linux.html)
- **Flux** (November 21) published a hands-on tutorial using `specify-cli` v1.4.3 on Linux. The authors ran initialization, the feature-creation script, and their overlay commands in a test project; they described the agent-driven steps from the installed skills rather than testing a full agent run. [\[flux.umin.ai\]](https://flux.umin.ai/blog/github-spec-kit-tutorial)

### Community Catalog by the Numbers

These are counts of distinct IDs in the public community catalogs at the v1.2.5 and v1.4.5 release tags, not calendar-month totals. The November 30 Jira bundle came after the second snapshot.

| Catalog | v1.2.5 (Oct 28) | v1.4.5 (Nov 25) | Change |
| --- | ---: | ---: | ---: |
| Extensions | [185](https://github.com/github/spec-kit/blob/v1.2.5/extensions/catalog.community.json) | [205](https://github.com/github/spec-kit/blob/v1.4.5/extensions/catalog.community.json) | +20 |
| Presets | [42](https://github.com/github/spec-kit/blob/v1.2.5/presets/catalog.community.json) | [44](https://github.com/github/spec-kit/blob/v1.4.5/presets/catalog.community.json) | +2 |
| Workflows | [2](https://github.com/github/spec-kit/blob/v1.2.5/workflows/catalog.community.json) | [5](https://github.com/github/spec-kit/blob/v1.4.5/workflows/catalog.community.json) | +3 |
| Bundles | [3](https://github.com/github/spec-kit/blob/v1.2.5/bundles/catalog.community.json) | [5](https://github.com/github/spec-kit/blob/v1.4.5/bundles/catalog.community.json) | +2 |

On December 4, the [public Spec Kit repository](https://github.com/github/spec-kit) had about **153,800 stars** and **13,800 forks**.

## SDD Ecosystem & Industry Trends

### What `converge` Caught

In [LogicStar's November 5 comparison](https://logicstar.ai/blog/spec-systems), all six builds of the same feature passed CI. Spec Kit 1.3.0's `converge` caught one real defect and, in a separate test, detected planted drift in **6 of 6 runs** when invoked. No run spotted the drift during an unrelated edit, but all 24 found it when asked directly to compare code and specs. The study covered one codebase and one main feature, with AI-assisted scoring alongside tests.

## November in Perspective

October made workflows composable. November gave teams more control over what runs, how it runs, and what stays optional. Moving task publication out of core made that last choice explicit: a team can keep the same spec-to-tasks process whether or not it publishes those tasks to GitHub. The reliability fixes carry an equally practical lesson: switching integrations should preserve a team's edits, and a failed upgrade should leave the project recoverable. Those details are what make a more configurable toolkit one teams can rely on.
