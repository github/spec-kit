# Contributing to Spec Kit

Hi there! We're thrilled that you'd like to contribute to Spec Kit. Contributions to this project are [released](https://help.github.com/articles/github-terms-of-service/#6-contributions-under-repository-license) to the public under the [project's open source license](LICENSE).

Please note that this project is released with a [Contributor Code of Conduct](CODE_OF_CONDUCT.md). By participating in this project you agree to abide by its terms.

## Prerequisites for running and testing code

These are one time installations required to be able to test your changes locally as part of the pull request (PR) submission process.

1. Install [Python 3.11+](https://www.python.org/downloads/)
1. Install [uv](https://docs.astral.sh/uv/) for package management
1. Install [Git](https://git-scm.com/downloads)
1. Have an [AI coding agent available](https://github.github.io/spec-kit/integrations/index.html)

<details>
<summary><b>💡 Hint if you are using <code>VSCode</code> or <code>GitHub Codespaces</code> as your IDE</b></summary>

<br>

Provided you have [Docker](https://docker.com) installed on your machine, you can leverage [Dev Containers](https://containers.dev) through this [VSCode extension](https://marketplace.visualstudio.com/items?itemName=ms-vscode-remote.remote-containers), to easily set up your development environment, with aforementioned tools already installed and configured, thanks to the `.devcontainer/devcontainer.json` file (located at the root of the project).

To do so, simply:

- Checkout the repo
- Open it with VSCode
- Open the [Command Palette](https://code.visualstudio.com/docs/getstarted/userinterface#_command-palette) and select "Dev Containers: Open Folder in Container..."

On [GitHub Codespaces](https://github.com/features/codespaces) it's even simpler, as it leverages the `.devcontainer/devcontainer.json` automatically upon opening the codespace.

</details>

## Submitting a pull request

> [!NOTE]
> If your pull request introduces a large change that materially impacts the work of the CLI or the rest of the repository (e.g., you're introducing new templates, arguments, or otherwise major changes), make sure that it was **discussed and agreed upon** by the project maintainers. Pull requests with large changes that did not have a prior conversation and agreement will be closed.

1. Fork and clone the repository
1. Set up this checkout's `.venv` and editable install using the [local development guide](https://github.github.io/spec-kit/how-to/local-development.html)
1. Make sure the CLI works: `.venv/bin/specify --help` (PowerShell on Windows: `.\.venv\Scripts\specify.exe --help`)
1. Create a new branch (see [Branch naming](#branch-naming) below)
1. Make your change, add tests, and make sure everything still works
1. Test the CLI functionality with a sample project if relevant
1. Push to your fork and submit a pull request
1. Wait for your pull request to be reviewed and merged.

Use a separate `.venv` per checkout or worktree and run the CLI and tests through
that environment's explicit executable paths. Follow [Testing setup](#testing-setup)
before running the manual slash-command tests described below.

Here are a few things you can do that will increase the likelihood of your pull request being accepted:

- Follow the project's coding conventions.
- Write tests for new functionality.
- Update documentation (`README.md`, `spec-driven.md`) if your changes affect user-facing features.
- Keep your change as focused as possible. If there are multiple changes you would like to make that are not dependent upon each other, consider submitting them as separate pull requests.
- Write a [good commit message](http://tbaggery.com/2008/04/19/a-note-about-git-commit-messages.html).
- Test your changes with the Spec-Driven Development workflow to ensure compatibility.

Accounts with three open pull requests may continue submitting changes, but additional submissions may be placed behind contributions from other authors in the review queue. Coding agents must follow the [agent-authored PR rules](#agent-authored-git-and-review-activity) before opening another pull request.

### Integration pull requests

Follow the [integration delivery boundary](design/integration.md#integration-delivery-boundary)
when adding or updating an integration. Keep integration-specific behavior in
its package; registry wiring, catalog metadata, integration-specific tests,
documentation, and agent-specific devcontainer tooling may accompany it in the
same PR, even though those files live outside the integration package.

If the integration requires changes to shared runtime behavior, integration
base classes, rendering, lifecycle management, CLI behavior, or core templates
or scripts, submit **at least two PRs**: one for the prerequisite shared behavior
and one for the integration. The prerequisite PR must justify the shared change
independently under the [evidence gate](#evidence-gate) and follow
[Testing deterministic behavior](#testing-deterministic-behavior), including
regression evidence for bug fixes. It must work and be testable without the new
integration; moving an agent-specific workaround into core does not justify it.

Identify the prerequisite PRs in the integration PR and merge them before
merging the integration PR. Changes outside the integration package that only
wire up or document the integration do not, by themselves, require a split.

### Evidence gate

A contribution is evaluated on the evidence it carries, not on how plausible its reasoning sounds. The same bar applies to everyone — human and AI-assisted contributions are judged identically.

A valid, in-scope change that arrives without evidence is not rejected outright. It may be labeled [`triage-can-wait`](#triage-and-author-labels) and held behind proven work until evidence is added, at which point it can be reprioritized.

What counts as evidence:

- **A reproduction or a linked real-world report** — a failing case, a stack trace, or a link to an issue where the problem actually occurred. "This could theoretically fail" reasoning on its own does not clear the gate.
- **A regression test that fails on `main` and passes with your change** — this proves both that the problem is real and that your change fixes it.
- **Scope discipline** — one concern per pull request. Split unrelated changes into separate PRs (see the [focused-change guidance](#submitting-a-pull-request) above); sprawling batch diffs are hard to review and slow to land.
- **Disclosed AI assistance** — if any AI tooling was involved, disclose it and its extent per [AI contributions in Spec Kit](#ai-contributions-in-spec-kit).

Speculative hardening is welcome, but it sits behind proven, evidence-backed work. If you can attach a reproduction and a failing test, your change moves to the front; if you can't yet, say so, and it will be queued rather than closed.

### Review rubric

Triaged items are weighed across seven dimensions, each scored `0`–`2` (`0` absent, `1` partial, `2` clearly demonstrated), for a maximum of 14. The score guides **prioritization** — it is not a hard pass/fail gate. The one firm rule is the [evidence gate](#evidence-gate) above: theoretical-only changes with no evidence are deprioritized.

| Dimension | What it measures |
|---|---|
| D1 — Real-world evidence | A reproduction or linked report, versus theory alone |
| D2 — Reachability / severity | Whether the issue can actually be hit, and how bad it is |
| D3 — Scope discipline | One focused concern per PR, no unrelated changes |
| D4 — Test evidence | A regression test that fails on `main` and passes with the change |
| D5 — Disclosure / understanding | AI use disclosed, and the author understands the change |
| D6 — Cost vs. benefit | Value delivered against added complexity and maintenance cost |
| D7 — Roadmap alignment | Fit with Spec Kit's goals and direction |

### Triage and author labels

Every triaged item receives one **verdict** label recording where it stands. **Author** labels signal the specific action needed to move an item forward.

Verdict (one per item):

| Label | Meaning |
|---|---|
| `triage-must-have` | Verdict: high-value, important work for Spec Kit — do first |
| `triage-nice-to-have` | Verdict: evidence-backed fix or greenlit feature — land after review |
| `triage-can-wait` | Verdict: valid and in-scope but deprioritized; held behind the evidence gate |
| `triage-out-of-scope` | Verdict: won't land in core — invalid, duplicate, off-mission, or redirected to an extension |

Author actions:

| Label | Meaning |
|---|---|
| `author-needs-proof` | The problem isn't demonstrated yet — supply a reproduction or a test that fails on `main` and passes with the change |
| `author-needs-tests` | Real change but missing a regression test — add one that fails before / passes after |
| `author-needs-rescope` | Sprawling or batched diff — split into one focused, single-concern PR |
| `author-needs-disclosure` | AI assistance not disclosed — disclose AI use per CONTRIBUTING |
| `author-needs-info` | Missing detail needed to assess — supply requested info |
| `author-needs-rebase` | Branch conflicts with `main` — rebase and resolve before it can be merged |
| `author-over-cap` | Over the 3-open-PR cap or repetitive batch submissions — please consolidate |
| `author-awaiting` | Waiting on author response (handed off to the existing stale workflow) |

Some pull requests are closed as `triage-out-of-scope` rather than merged — most commonly
when the same change is already in `main`, when a request is better served as a community
extension, when an existing feature already covers it, or when a catalog change came in as
a direct edit instead of a submission issue. A close always comes with a comment explaining
why and, where relevant, where to go instead.

For further reading on the thinking behind this gate, see [one maintainer's perspective on AI-sourced contributions](https://blog.manorrock.com/blog/2026/09/08/spec_kit_ai_source.html). That piece is a personal viewpoint, not project policy — the policy is what's documented here.

### Community catalog submissions

To add or update a community extension, preset, bundle, or workflow step in the catalog, **open an
`[Extension]` / `[Preset]` / `[Bundle]` / `[Workflow Step]` submission issue** — do not edit
`extensions/catalog.community.json` (or the preset/bundle/step catalogs) directly in a pull
request. Opening the form applies the `triage-must-have` intake verdict but does
not start validation. During triage, a maintainer applies the component's submission
label (`workflow-step-submission` for workflow steps) to start the automated workflow.
It validates release metadata, pinned download URLs, and digests; successful
validation proposes a draft catalog PR for maintainer review.
A hand-edited catalog PR bypasses that validation and will be closed with a pointer back
to the issue flow.

This applies to **new entries, version updates, and repairs alike** — a version bump or a
fix to a broken entry is still an update and needs the same validation. Always pin
`download_url` to a release tag (e.g. `.../releases/download/<tag>/...` or
`.../archive/refs/tags/<tag>.zip`); never use `releases/latest/`.
Workflow-step submissions still require a pinned archive `download_url` as release
provenance and evidence for the author's direct-archive installation test. Catalog
installation uses separate tag-pinned individual file URLs and per-file digests;
see [Community Workflow Step Types](docs/community/workflow-steps.md).

### External agent adapters

External integrations adapt the host's commands and extension/preset
contributions; they do not redistribute a core command inventory. Publish a
standalone package with root `integration.yml` and `__init__.py`, then advertise
its pinned archive URL and preferably its SHA-256 in a catalog. Registering a
catalog only enables discovery/download; importing executable adapter code
requires the user's trust decision and an install-enabled source. Follow the
[integration API and lifecycle design](design/integration.md#external-adapter-package-contract)
and [integration catalog contribution guide](docs/integrations/contributing.md).
Add public-path positive and negative tests rather than injecting test classes
directly into the registry; include fresh-process loading and rollback evidence.

### Branch naming

When an issue exists, name the branch `<type>/<issue-number>-<short-slug>`.
For PR-only changes without an issue, use `<type>/<short-slug>` instead.
Choose the prefix from:

| Prefix | When to use | Example |
|---|---|---|
| `feat/` | New features | `feat/2342-workflow-cli-alignment` |
| `fix/` | Bug fixes | `fix/2653-paths-only-validation` |
| `docs/` | Documentation changes | `docs/2677-branch-naming-convention` |
| `community/` | Community catalog additions | `community/2492-add-mde-extension` |
| `chore/` | Maintenance, tooling, CI | `chore/2366-editorconfig` |

Put an existing issue number immediately after the prefix to make the branch
traceable; do not add a PR number later for PR-only changes. Keep the slug
short, descriptive, and kebab-case.

## Development workflow

### Catalog compatibility

Declare a `requires.speckit_version` range in both the published manifest and
the catalog entry for a new release. Use identical ranges and cap them before
the next major version of Spec Kit. For example, use `>=1.2.0,<2.0.0` on 1.x.

After setting up the project environment, check a proposed catalog entry against
the published manifest before submitting it. Run this command with the relevant
catalog path, catalog family, entry ID, and local copy of the published manifest:

```bash
uv run python .github/scripts/check_catalog_submission.py workflows/catalog.community.json workflows example-workflow ./workflow.yml
```

The checker accepts all six catalog families and can also read the manifest from
the downloaded release ZIP.

### Does Spec Kit use Spec Kit?

Yes — we dogfood Spec Kit while developing Spec Kit, especially for substantial
features and changes to the development workflow. Contributors are asked to test
relevant changes through the Spec-Driven Development commands. The
[feature assessment workflow](https://github.com/github/spec-kit/blob/main/.github/workflows/feature-assess.md)
is currently the automated dogfooding path: its setup uses the CLI from the
current checkout to initialize Copilot and install the `assess` extension, after
which Copilot follows the generated assessment skills against feature requests.
The other agentic workflows currently operate independently of the Specify CLI.

This does not mean every change goes through the full workflow. Small fixes can
use the normal issue, pull request, review, and test process. Dogfooding
scaffolding and artifacts under `.github/agents/`, `.github/prompts/`,
`.github/copilot-instructions.md`, `.grok/`, `.specify/`, and `specs/` are
intentionally gitignored. The automated assessment workflow is ephemeral and
neither commits nor pushes its generated Copilot skills, so its output does not
enter repository history.

### Workflow expectations

When working on spec-kit:

1. Test changes with the `specify` CLI commands (`/speckit.specify`, `/speckit.plan`, `/speckit.tasks`) in your coding agent of choice
2. Verify templates are working correctly in `templates/` directory
3. Test script functionality in the `scripts/` directory
4. Ensure memory files (`memory/constitution.md`) are updated if major process changes are made

### Testing deterministic behavior

Behavioral changes to repository-maintained code or configuration that runs or
controls execution without an LLM require tests for both intended behavior
(positive cases) and relevant invalid inputs, failures, or prevented behavior
(negative cases). This includes Python, shell, and PowerShell code in the CLI,
core scripts, extensions, presets, and tooling; workflow step types; and
execution wiring such as script selection, workflow shell steps, and CI `run:`
steps. Existing tests count when they cover the changed behavior.

Behavioral changes to repository-maintained or generated PowerShell
functionality must include reproducible evidence of compatibility with
PowerShell 7, the minimum supported version. All PowerShell scripts in the
repository and all generated PowerShell functionality MUST support PowerShell
7 and later. Check syntax, cmdlet and parameter availability, .NET APIs,
encoding, and process/runtime behavior against that baseline.

The repository test suite and CI run PowerShell tests only on PowerShell 7+
(`pwsh`).

Bug fixes also need a regression test that fails before the fix and passes
afterward. If a baseline or an execution path cannot be tested automatically,
explain the limitation and provide reproducible evidence for the affected
success and failure paths. Prompt-only and other non-behavioral edits do not
require invented tests.

### Recommended validation flow

For the smoothest review experience, validate changes in this order:

1. **Run focused automated checks first** — use the quick verification commands [below](#automated-checks) to catch scaffolding and configuration regressions early.
2. **Run manual workflow tests second** — if your change affects slash commands or the developer workflow, follow the [manual testing](#manual-testing) section to choose the right commands, run them in an agent, and capture results for your PR.

### Automated checks

#### Agent configuration and wiring consistency

```bash
.venv/bin/python -m pytest tests/test_agent_config_consistency.py -q
```

Run this when you change agent metadata, context update scripts, or integration wiring.
In PowerShell on Windows, use `.\.venv\Scripts\python.exe` instead of
`.venv/bin/python`. Complete the [local environment setup](https://github.github.io/spec-kit/how-to/local-development.html#1-prepare-the-checkout)
first.

#### Running the full test suite

Complete the [local environment setup](https://github.github.io/spec-kit/how-to/local-development.html#1-prepare-the-checkout),
then run `pytest` through this checkout's interpreter:

```bash
.venv/bin/python -m pytest tests -q
```

In PowerShell on Windows:

```powershell
.\.venv\Scripts\python.exe -m pytest tests -q
```

On macOS, use `LC_ALL=en_US.UTF-8 .venv/bin/python -m pytest tests -q`
so Bash Unicode handling uses a UTF-8 locale.

Install PowerShell 7+ and put `pwsh` on `PATH` to exercise the PowerShell
cases. Without `pwsh`, those cases are skipped locally. Set
`SPECKIT_TEST_REQUIRE_PWSH=1` (as CI does) to fail instead of skipping when
`pwsh` is missing. An installed host older than 7 fails the version check.

Explicit environment paths prevent tests from importing another checkout's
editable install. Start with the affected test files; run the full suite when
the change requires broader regression coverage.

See [Python version support](SUPPORT.md#python-version-support) for the routine
and full scheduled/manual CI matrices, compatibility policy, and minimum-version
lifecycle.

#### Security checks

```bash
uvx --from pip-audit==2.10.0 pip-audit --disable-pip --require-hashes -r .github/security-audit-requirements.txt --progress-spinner off
```

This command audits the committed hashed requirements snapshot. Pull request,
push, and manual CI runs use the same snapshot so their results stay
deterministic. If dependency metadata changes, refresh and commit the snapshot
before auditing it:

```bash
uv pip compile pyproject.toml --extra test --universal --upgrade --generate-hashes --quiet --no-header --output-file .github/security-audit-requirements.txt
```

The scheduled CI audit resolves the runtime and `test` extra dependency set
across the supported Python and OS matrix to catch newly published advisories.
Upstream package releases drift over time, so even an unrelated PR touching
`pyproject.toml` can fail the `Lint & dependency audit` check until the committed file
is regenerated with the command above and re-committed.

The `lint.yml` workflow runs Ruff, documentation lint, shell checks, and the
committed dependency audit in one job with shared checkout and tool setup.
Independent checks still run after another check fails, and any failure fails
the job. The scheduled dependency-audit matrix runs separately.

#### Shell scripts

```bash
git ls-files -z -- '*.sh' | xargs -0 shellcheck --severity=error
```

The CI `lint.yml` ShellCheck step currently reports and blocks only
error-severity findings. Warnings such as SC2155 are intentionally outside this
check until a follow-up cleanup tightens the threshold.

### Manual testing

#### Testing setup

Follow the [local development guide](https://github.github.io/spec-kit/how-to/local-development.html#1-prepare-the-checkout)
to create this checkout's `.venv` and install it in editable mode. From the
Spec Kit repository root, initialize a separate test project with that CLI:

```bash
.venv/bin/specify init <temp-dir>/speckit-test --integration <agent>
cd <temp-dir>/speckit-test
```

In PowerShell on Windows, use `.\.venv\Scripts\specify.exe` instead of
`.venv/bin/specify`. Open the generated project in your agent. If further CLI
commands are needed from that directory, use the absolute path to the original
checkout's `.venv` executable, not a globally installed `specify`.

#### Manual testing process

Any change that affects a slash command's behavior requires manually testing that command through a coding agent and submitting results with the PR.

1. **Identify affected commands** — use the [prompt below](#determining-which-tests-to-run) to have your agent analyze your changed files and determine which commands need testing.
2. **Set up a test project** — scaffold from your local branch (see [Testing setup](#testing-setup)).
3. **Run each affected command** — invoke it in your agent, verify it completes successfully, and confirm it produces the expected output (files created, scripts executed, artifacts populated).
4. **Run prerequisites first** — commands that depend on earlier commands (e.g., `/speckit.tasks` requires `/speckit.plan` which requires `/speckit.specify`) must be run in order.
5. **Report results** — paste the [reporting template](#reporting-results) into your PR with pass/fail for each command tested.

#### Reporting results

Paste this into your PR:

```markdown
## Manual test results

**Agent**: [e.g., GitHub Copilot in VS Code]  |  **OS/Shell**: [e.g., macOS/zsh]

| Command tested | Notes |
|----------------|-------|
| `/speckit.command` | |
```

#### Determining which tests to run

Copy this prompt into your agent. Include the agent's response (selected tests plus a brief explanation of the mapping) in your PR.

```text
Read CONTRIBUTING.md, then run `git diff --name-only main` to get my changed files.
For each changed file, determine which slash commands it affects by reading
the command templates in templates/commands/ to understand what each command
invokes. Use these mapping rules:

- templates/commands/X.md → the command it defines
- scripts/bash/Y.sh or scripts/powershell/Y.ps1 → every command that invokes that script (grep templates/commands/ for the script name). Also check transitive dependencies: if the changed script is sourced by other scripts (e.g., common.sh is sourced by create-new-feature.sh, check-prerequisites.sh, setup-plan.sh), then every command invoking those downstream scripts is also affected
- templates/Z-template.md → every command that consumes that template during execution
- src/specify_cli/*.py → CLI commands (`specify init`, `specify check`, `specify extension *`, `specify preset *`); test the affected CLI command and, for init/scaffolding changes, at minimum test /speckit.specify
- extensions/X/commands/* → the extension command it defines
- extensions/X/scripts/* → every extension command that invokes that script
- extensions/X/extension.yml or config-template.yml → every command in that extension. Also check if the manifest defines hooks (look for `hooks:` entries like `before_specify`, `after_implement`, etc.) — if so, the core commands those hooks attach to are also affected
- presets/*/* → test preset scaffolding via `specify init` with the preset
- pyproject.toml → packaging/bundling; test `specify init` and verify bundled assets

Include prerequisite tests (e.g., T5 requires T3 requires T1).

Output in this format:

### Test selection reasoning

| Changed file | Affects | Test | Why |
|---|---|---|---|
| (path) | (command) | T# | (reason) |

### Required tests

Number each test sequentially (T1, T2, ...). List prerequisite tests first.

- T1: /speckit.command — (reason)
- T2: /speckit.command — (reason)
```

## AI contributions in Spec Kit

> [!IMPORTANT]
>
> If you are using **any kind of AI assistance** to contribute to Spec Kit,
> it must be disclosed in the pull request or issue.

We welcome and encourage the use of AI tools to help improve Spec Kit! Many valuable contributions have been enhanced with AI assistance for code generation, issue detection, and feature definition.

That being said, if you are using any kind of AI assistance (e.g., agents, ChatGPT) while contributing to Spec Kit,
**this must be disclosed in the pull request or issue**. When AI assistance was used, the disclosure must name:

- **The agent/tool** — e.g., GitHub Copilot, Claude Code, ChatGPT.
- **The model(s)** — e.g., Claude Opus 4.x, GPT-5.
- **The settings/mode** — e.g., reasoning effort, and whether it ran autonomously or under human supervision.
- **The extent** — e.g., documentation comments vs. code generation.

If your PR responses or comments are being generated by an AI, disclose that as well, naming the same agent, model(s), settings/mode, and extent.

As an exception, trivial spacing or typo fixes don't need to be disclosed, so long as the changes are limited to small parts of the code or short phrases. The catalog-submission issue forms (extension, preset, and bundle submissions) feed content-neutral validation automation rather than code review, so they carry no disclosure field and are exempt from this requirement. Spec Kit's own bundled agentic workflows (the automated bug-fix and community-catalog prompts under `.github/workflows/`) are likewise exempt: they run as a fixed, known agent and open draft PRs for maintainer review, so their agent identity is inherent to the workflow rather than self-declared per contribution.
The trivial-fix exception does not waive the disclosures below for agents acting
on behalf of a contributor; the bundled workflows retain their exception.

An example disclosure:

> Implemented with GitHub Copilot using Claude Opus 4.x in agent/autonomous mode; code generation.

Or a more detailed disclosure:

> I consulted ChatGPT (GPT-5, default settings, human-supervised) to understand the codebase, but the solution
> was fully authored manually by myself.

Failure to disclose this is first and foremost rude to the human operators on the other end of the pull request.

To be clear, this disclosure does not change the level of scrutiny a contribution receives — the same evidence bar applies to
everyone, human and AI-assisted alike. It simply gives maintainers visibility into which models and settings are being used and to
what extent, which in turn helps us judge whether our [`AGENTS.md`](./AGENTS.md) guidance needs refinement over time.

In a perfect world, AI assistance would produce equal or higher quality work than any human. That isn't the world we live in today, and in most cases
where human supervision or expertise is not in the loop, it's generating code that cannot be reasonably maintained or evolved.

### Agent-authored Git and review activity

For an agent acting on behalf of a contributor, disclosure is continuous: the
PR body, each agent-authored commit, and each AI-generated PR comment or reply
must independently identify the agent's involvement. A PR-body disclosure does
not cover later commits or review rounds.

- **Before opening a PR:** Check whether the filing account already has three
  open PRs in this repository. If so, explain that another submission may
  receive lower review priority and obtain the filer's explicit permission.
  Without it, including during autonomous operation, leave the work on a branch
  and report that confirmation is required. Repository-owned `gh-aw` maintenance
  workflows are exempt from this count check.
- **For every agent-authored commit:** Include an `Assisted-by:` trailer naming
  the actual agent and model and whether it acted `autonomous` or `supervised`,
  for example, `Assisted-by: GitHub Copilot (model: Claude Opus 4.8, autonomous)`.
  Use `model: unknown` only if the model genuinely cannot be determined. Use
  `supervised` only if a human authored or line-by-line reviewed the change
  before commit. Do not hide agent authorship behind the operator's git
  identity or remove tool-generated `Co-authored-by:` trailers.
- **For each AI-generated PR comment:** Identify the contributor on whose
  behalf it is posted, the agent, model, settings/mode, and extent of AI
  involvement. Restate this in every review-round summary, not just the PR
  body. Post one top-level summary per round with the changes and commit SHA;
  reply inline only for disagreement, deferral, or a non-obvious fix, and keep
  those replies brief. Do not resolve conversations on a reviewer's behalf.
  Avoid emoji, celebratory framing, checklist mirroring, and restating the
  reviewer's comments. Re-request review once, after all feedback is addressed.

Fast responses do not replace disclosure: do not post an unexplained "Done" or
push an undisclosed fix moments after review. Do not claim personal human review
or testing for an automated change; describe the automation truthfully.

### What we're looking for

When submitting AI-assisted contributions, please ensure they include:

- **Clear disclosure of AI use** - You are transparent about AI use, naming the agent/tool, model(s), settings/mode, and the degree to which you're using it for the contribution
- **Human understanding and testing** - You've personally tested the changes and understand what they do
- **Clear rationale** - You can explain why the change is needed and how it fits within Spec Kit's goals
- **Concrete evidence** - Include test cases, scenarios, or examples that demonstrate the improvement
- **Your own analysis** - Share your thoughts on the end-to-end developer experience

### What we'll close

We reserve the right to close contributions that appear to be:

- Untested changes submitted without verification
- Generic suggestions that don't address specific Spec Kit needs
- Bulk submissions that show no human review or understanding

### Guidelines for success

The key is demonstrating that you understand and have validated your proposed changes. If a maintainer can easily tell that a contribution was generated entirely by AI without human input or testing, it likely needs more work before submission.

Contributors who consistently submit low-effort AI-generated changes may be restricted from further contributions at the maintainers' discretion.

Please be respectful to maintainers and disclose AI assistance.

## Resources

- [Spec-Driven Development Methodology](./spec-driven.md)
- [How to Contribute to Open Source](https://opensource.guide/how-to-contribute/)
- [Using Pull Requests](https://help.github.com/articles/about-pull-requests/)
- [GitHub Help](https://help.github.com)
