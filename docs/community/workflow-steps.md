# Community Workflow Step Types

Custom step packages add executable Python `type:` implementations beyond
Spec Kit's built-in workflow step types. They are distinct from
[workflow definitions](workflows.md), which compose steps into processes.

> [!NOTE]
> Maintainers validate submission metadata and package shape; they do not
> review, audit, endorse, or support submitted Python code. You must vet the
> exact release, dependencies, and side effects before installation and use.
> Installation copies and validates files without importing Python, but later
> `specify workflow add`, `update`, `run`, and `resume` load installed step
> packages and execute import-time code with your privileges, even before
> checking for workflow updates or executing a particular custom step.

## Available Step Types

This directory is generated from
[`workflows/step-catalog.community.json`](https://github.com/github/spec-kit/blob/main/workflows/step-catalog.community.json),
alphabetically by name. Detail pages show the current catalog release, source
and package-file links, per-file checksums where provided, and review guidance.
Missing metadata is explicitly marked; declared Spec Kit compatibility is
advisory, not enforced by the installer. Repository stars are captured at
documentation build time and are not an endorsement.

[!INCLUDE [Community workflow step directory](../_generated/workflow-step-directory.md)]

Inspect active step catalog sources and advertised releases:

```bash
specify workflow step catalog list
specify workflow step search
specify workflow step info <id> --versions
```

The built-in community source is discovery-only. A listing does not make
`specify workflow step add <id>` installable through that source. Review active
sources and the exact package before using a separately vetted install-allowed
catalog or an explicitly reviewed archive or local package. Per-file catalog
digests do not verify a release archive; follow the
[checksum-before-install guidance](../workflow-steps/cli.md#install-from-an-archive-url).

## Contribute a step type

Use the
[Workflow Step Type Submission](https://github.com/github/spec-kit/issues/new?template=workflow_step_submission.yml)
issue form for new entries, version updates, and metadata corrections.
The form applies only `triage-must-have`; a maintainer applies
`workflow-step-submission` during triage to start automated metadata validation.
Successful validation proposes a draft catalog PR. Automation never installs,
imports, executes, or reviews submitted Python.

The [publishing guide](../workflow-steps/publishing.md) owns the package and
submission contracts, release pinning, per-file digests, author evidence, and
validation outcomes. Do not maintain a second Markdown listing.

## See also

- [Step overview](../workflow-steps/overview.md)
- [Step installation CLI](../workflow-steps/cli.md)
- [Step catalogs, releases, and trust](../workflow-steps/catalogs.md)
- [Developing custom packages](../workflow-steps/developing.md)
- [Publishing and submitting step types](../workflow-steps/publishing.md)
- [Decision 0.9.0 compatibility and dependency notes](../workflow-steps/decision.md)
- [Community workflow definitions](workflows.md)
