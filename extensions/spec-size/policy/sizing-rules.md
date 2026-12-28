# Specification sizing rules

Decide whether a candidate spec fits one reviewable pull request or should be
split. The rules measure **reviewability** (independent outcomes, architectural
areas, deployable services), not lines of code. This file holds rules only; the
flow is in `commands/assess.md` and the procedure in `checks/assess.md`.

## Signals

- **User stories**: each `User Story` heading with its id (e.g. `[US1]`).
- **Scenarios**: Given/When/Then blocks, assigned to the nearest preceding story.
- **outcome**: the specific user/business result a story delivers.
- **releaseUnit**: the unit that ships, is enabled, and is rolled back together.
- **architecturalAreas**: from `frontend`, `api`, `domain`, `data`, `messaging`,
  `notifications`, `identity`, `infrastructure`, `observability`,
  `external-integration`. Tests and the spec document are not areas.
- **deployableServices**: distinct deployable units affected.
- **integrationBoundaries**: external systems or cross-service contracts.
- **dataImpact**: `none`, `local`, `shared-contract`, or `migration`.
- **operationalRisk**: `routine`, `sensitive`, or `critical`.

Explicit `Sizing Metadata` in a story (`Outcome`, `Release Unit`,
`Architectural Areas`) is authoritative. Infer only missing values and label
them.

### Classification constraints

- An outcome is a specific, independently demonstrable result. A product name
  or umbrella phrase ("manage data", "use the application") is not an outcome.
- Different primary user goals, entities, or workflows get different outcomes,
  unless one is strictly required to complete the other.
- Stories with different screens, external data contracts, or failure modes do
  not share a release unit without explicit evidence in the spec.
- When ambiguous, choose the narrower classification and note the ambiguity.

## Measures

**Cohesion** = cohesive story pairs ÷ all story pairs (one story = `1.0`).
A pair is cohesive only if all hold:

1. same specific outcome (not an umbrella);
2. same release unit;
3. at least one shared architectural area;
4. same primary user journey.

Thresholds: `>= 0.75` cohesive; `0.50–0.75` review; `< 0.50` fragmented.

**Architectural breadth**: distinct areas across the scope and all stories.

**Service count**: distinct `deployableServices`.

## Split triggers

Each rule returns one result:

- **Triggered:** evidence satisfies the condition.
- **Not triggered:** evidence proves the condition false.
- **Unknown:** required evidence is missing.

Never treat an unknown count as zero, or two unknown classifications as
matching. Name each unknown rule and its missing evidence in the report.

The verdict is `consider splitting` if any rule is triggered. Otherwise it is
`insufficient evidence` if any rule is unknown, else `fits one PR`.

| Rule | Trigger | Remedy |
| --- | --- | --- |
| `COH001` | Cohesion below `0.75` | Split by outcome / release unit |
| `SIZ001` | 9+ stories and cohesion below `0.75` | Split by outcome / release unit |
| `SIZ002` | More than 30 scenarios and a story with more than 6 | Split dense workflows |
| `ARC001` | 4+ areas and 2+ deployable services | Split by deployable boundary |
| `ARC002` | `migration` or `critical` risk across 2+ deployable services | Separate rollout/migration work |

## Advisories

Reported only; they never change the verdict.

| Rule | Condition |
| --- | --- |
| `WARN001` | Fewer than 3 or more than 6 stories |
| `WARN002` | Fewer than 9 or more than 24 scenarios |
| `WARN003` | A story has fewer than 3 or more than 5 scenarios |
| `WARN004` | Cohesion below `0.75` |
| `WARN005` | 4+ architectural areas |
| `WARN006` | Integration boundary, shared contract, migration, sensitive or critical risk |

## Split strategies

Pick the best fit; combine if needed.

1. **Vertical slice**: smallest end-to-end user-visible increment first. Default.
2. **Scaffold then behavior**: contracts/data/stubs, then logic, UI, edge cases.
3. **Sub-capability**: independent outcomes or release units.
4. **Feature-flag increments**: merge behind a flag, enable when complete.
5. **Prerequisite refactor first**: enabling refactor as its own spec.

Order slices by dependency and state what each unblocks. Each slice becomes its
own specify run and PR. Branching is decided by core specify, not sizing.

## Validated terminal slices

A split is valid only if every slice has been drafted as a candidate (stories,
scenarios, sizing metadata, dependencies, exclusions) and evaluated with the
same rules, with verdict `fits one PR`. A slice that still fires a rule is
refined and its children evaluated.

Each child must:

- be a strict subset of its parent's scope;
- reduce at least one dimension behind a fired rule (fired-rule count,
  outcomes, release units, services, areas, stories, scenarios);
- introduce no new fired rule.

A shared prerequisite may be referenced by several slices but has one owner.
Together the slices must preserve the full original scope.

Limits: refinement depth 3; 20 evaluated candidates including the original; no
repeated candidate fingerprint. Fingerprints include canonical story and scenario
scope, outcomes, release units, areas, services, scenario counts, data impact,
and risk. If a limit is hit, a fingerprint repeats, or a child makes no progress:
report `manual decomposition required` with the unresolved rules, and stop.
Offer no choices and save nothing.

## Split-plan file

Written only on Accept or Save, to `.specify/spec-sizing-split-plans/<short-name>.md`.

**Path safety (do this before any directory listing, `mkdir`, or write):**

- Inspect each existing path component without following links: `.specify`,
  `.specify/spec-sizing-split-plans`, and the target file. None may be a
  symlink, junction, or other reparse point, even a dangling one or one that
  points inside the project.
- Each existing directory must be a real directory whose resolved path stays
  inside the resolved project root. A missing plans directory may be created
  only after `.specify` passes; check it again after creating it.
- Check the final target name, including any suffix, immediately before writing.
  A linked target is unsafe, not a name collision: do not try another suffix.
- If any check fails or cannot be performed, report the unsafe path and stop.
  Write nothing, do not remove or replace the link, and do not save elsewhere.

File rules:

- `<short-name>`: 2–4 word kebab-case name from the original request, using only
  `a-z`, `0-9`, and `-`. Never overwrite; add the shortest numeric suffix
  (`-2`, `-3`) that is unique.
- Begin with `## Original user prompt` and a fenced `text` block copied
  verbatim from the input, including whitespace and line breaks. Use a fence
  longer than any backtick run in the prompt.
- Follow with one numbered heading and one command block per slice, in
  dependency order, separated by blank lines. Nothing else: no file title,
  report, tables, verdicts, rule IDs, metadata, or rationale.
- Prompts name one outcome and one release unit, are grounded in the request,
  and invent no requirements or command options. Label unknowns as unknown.
- Replace `<specify invocation>` with the one under "Saved prompt invocation" in
  the assess command. Never guess an integration's syntax or save a
  placeholder; if none is available, report the error and stop.
- Verify the saved prompt matches the input exactly; correct any mismatch
  before proceeding, or report the error and stop if verification fails.

````markdown
## Original user prompt

```text
<original user prompt, verbatim>
```

## <n>. <slice title>

```text
<specify invocation> <short plain-language description of the slice's outcome>
  - Include:
    - <key behavior and constraints in this slice>
  - Release unit: <release unit>
  - Exclude: <behavior outside this slice>
  - Depends on: <earlier slice numbers or none>
```
````

The original prompt is reference only; Accept still hands off only slice 1.

This file never creates or changes a feature directory, branch, spec,
checklist, or `.specify/feature.json`.
