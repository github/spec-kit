# Developing workflows

A workflow package contains a `workflow.yml` definition and any scripts, modules, or resources it references. Start with a small local definition, exercise success and failure paths, then package a versioned release.

## Package layout

```text
my-workflow/
├── workflow.yml
├── README.md
├── LICENSE
├── CHANGELOG.md
└── scripts/
```

A bare YAML file is enough for a simple workflow. Directory and archive installation preserve companion files; a raw YAML URL does not download adjacent repository files. Archives can contain the package at their root or inside one top-level directory.

Resolve companion files with `context.workflow_dir` or the shell's `SPECKIT_WORKFLOW_DIR`, not the caller's working directory.

## Bundled SDD example

Workflows are defined in YAML files. Here is the built-in **Full SDD Cycle** workflow that ships with Spec Kit:

```yaml
schema_version: "1.0"
workflow:
  id: "speckit"
  name: "Full SDD Cycle"
  version: "1.0.2"
  author: "GitHub"
  description: "Runs specify → plan → tasks → implement with review gates"

requires:
  speckit_version: ">=0.15.1"
  integrations:
    any:
      - "alquimia"
      - "claude"
      - "copilot"
      - "gemini"
      - "opencode"

inputs:
  spec:
    type: string
    required: true
    prompt: "Describe what you want to build"
  integration:
    type: string
    default: "auto"
    prompt: "Integration to use (e.g. claude, copilot, gemini; 'auto' uses the project's initialized integration)"
  speckit_review_spec_verdict:
    type: string
    default: ""
  speckit_review_plan_verdict:
    type: string
    default: ""

steps:
  - id: specify
    command: speckit.specify
    integration: "{{ inputs.integration }}"
    input:
      args: "{{ inputs.spec }}"

  - id: review-spec
    type: gate
    verdict_input: speckit_review_spec_verdict
    message: "Review the generated spec before planning."
    options: [approve, reject]
    on_reject: abort

  - id: plan
    command: speckit.plan
    integration: "{{ inputs.integration }}"
    input:
      args: "{{ inputs.spec }}"

  - id: review-plan
    type: gate
    verdict_input: speckit_review_plan_verdict
    message: "Review the plan before generating tasks."
    options: [approve, reject]
    on_reject: abort

  - id: tasks
    command: speckit.tasks
    integration: "{{ inputs.integration }}"
    input:
      args: "{{ inputs.spec }}"

  - id: implement
    command: speckit.implement
    integration: "{{ inputs.integration }}"
    input:
      args: "{{ inputs.spec }}"
```

This produces the following execution flow:

```mermaid
flowchart TB
    A["specify<br/>(command)"] --> B{"review-spec<br/>(gate)"}
    B -- approve --> C["plan<br/>(command)"]
    B -- reject --> X1["⏹ Abort"]
    C --> D{"review-plan<br/>(gate)"}
    D -- approve --> E["tasks<br/>(command)"]
    D -- reject --> X2["⏹ Abort"]
    E --> F["implement<br/>(command)"]

    style A fill:#49a,color:#fff
    style B fill:#a94,color:#fff
    style C fill:#49a,color:#fff
    style D fill:#a94,color:#fff
    style E fill:#49a,color:#fff
    style F fill:#49a,color:#fff
    style X1 fill:#999,color:#fff
    style X2 fill:#999,color:#fff
```

Run it with:

```bash
specify workflow run speckit -i spec="Build a kanban board with drag-and-drop task management"
```

## Test locally

```bash
specify workflow run ./workflow.yml --input key=value
specify workflow status <run_id>
specify workflow resume <run_id>
specify workflow add ./my-workflow --dev
specify workflow info my-workflow
```

`run` validates before execution and then executes the definition; it is not a dry-run validator. Use a disposable initialized project for examples that can modify files or invoke agents. There is no `specify workflow validate` command. `info` displays metadata and steps, not a complete safety review.

Cover valid and invalid inputs, gate verdicts and rejection policies, step failures, interrupted/failed resume, nested calls, and concurrent items when applicable. A completed step is not repeated on resume, but an uncheckpointed side effect can repeat; make external writes safe to retry.

## Authoring practices

- Keep steps focused and place gates at meaningful decision points.
- Give inputs descriptive prompts, appropriate types, sensible defaults, and enums for fixed choices.
- Declare integration defaults and allow per-step overrides. `requires.integrations` documents expectations, not enforced permissions.
- Read prior-step outputs only after those steps have run; `default` handles null or empty text, not every possible expression error.
- Prefer strict shell steps with environment bindings for dynamic data. Document destructive operations, credentials, network calls, and other side effects. Gates do not make untrusted shell text safe.

## See also

- [Workflow YAML and execution semantics](api.md)
- [Built-in step types](../workflow-steps/types.md)
- [Expressions and shell safety](expressions.md)
- [Publishing workflows](publishing.md)
- [Developing custom step packages](../workflow-steps/developing.md)

## Testing isolated child workflows

Use an installed source workflow and a precreated execution directory with
`execution.mode: subprocess`. Keep companion-file references rooted in
`context.workflow_dir`; the worker cwd is the execution project. Map every
input explicitly, including verdict inputs needed for resume. Resume the
parent run and verify that completed effects, scaffold contents and timestamps
do not change when a new worker continues after a gate.

Use real installed step/function fixture packages for subprocess tests.
Parent-process monkeypatches and registry objects do not cross the boundary.
Exercise successful work, invalid roots, worker exceptions, checkpoint failure,
worker loss, stdin EOF and scoped cancellation. Run a concurrent two-project
bootstrap with the built-in init offline to check process isolation. Test
native Windows job/startup behavior on Windows; POSIX results do not establish
native parity. Keep homes, credentials and temporary paths isolated in test
launchers; production workers inherit ordinary tool configuration.

For lifecycle regressions, exchange a selected directory at a synchronized
selection/launch boundary, and rename/recreate a paused execution root. Verify
refusal before resume artifact changes. Exercise descriptor cancellation with
an acquisition barrier and an unrelated sentinel, partial thread construction,
and a non-detached diagnostic helper whose heartbeat must stop before return.
Historical fixtures must remove root identities, rather than only relabel a v4
checkpoint. Keep completed replay and optional declared verdict controls.

Source exchange tests distinguish framework reads from trusted pathname I/O.
Definitions, manifests, owned Python imports and read-only resource APIs read
through retained source directories. Logical `workflow_dir`, `__file__`,
`resource_path` and `as_file` paths remain writable at the source. Reads through
those returned paths, and explicit resource write/update operations, are trusted
workload I/O outside the anchored-read guarantee. Verify both anchored lazy reads
and persistent file creation/atomic replacement; no source copies are made.

Native extension discovery uses the runtime's extension suffix order within the
owned package. The primary binary loads through CPython's standard
`ExtensionFileLoader` from its logical pathname, outside the replacement
protection above. Native dependencies follow normal OS loading rules. Framework
resource reads remain anchored, including resources in native subpackages.
Removing Python registrations does not unload native libraries, reverse native
initialization effects or reset static state; native hot reload is not promised.
