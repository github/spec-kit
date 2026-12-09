# Specification sizing assessment

Procedure used by the sizing hook to assess a candidate spec held in context.
It is read-only: create no files, directories, or branches. It asks the user
nothing. Assess each distinct candidate once.

## 1. Extract signals

From the candidate, extract per the policy:

- Each user story (id, title) and its Given/When/Then scenarios.
- Per story: `outcome`, `releaseUnit`, `architecturalAreas`.
- Scope level: `deployableServices`, `integrationBoundaries`, `dataImpact`,
  `operationalRisk`.

Explicit `Sizing Metadata` is authoritative. Infer only missing values and mark
them `(inferred)`. Use `unknown` rather than guessing. Do not add stories or
scenarios.

## 2. Measure

Story count, scenario count (total and per story), cohesion, architectural
breadth, and deployable-service count, as defined in the policy.

## 3. Evaluate

Apply every split-trigger rule and advisory warning from the policy.
Verdict: `consider splitting` if any rule is triggered; otherwise
`insufficient evidence` if any rule is unknown, else `fits one PR`.

## 4. Build a split plan (only if splitting)

Follow the policy's validated terminal-slice planning. Every slice must be
`fits one PR`, together the slices must cover the full original scope, and
slices are ordered by dependency. Prepare each slice's copy-ready prompt.

If planning fails, report the error or `manual decomposition required` with
the unresolved rules, then stop. Offer no choices and do not run core.

## 5. Compose the report

Plain Markdown, no HTML, no code fence, headed `## Specification sizing assessment`:

1. **User stories**: table of id, title, outcome, release unit, architectural
   areas, scenario count. Mark inferred values.
2. **Architectural boundaries**: architectural areas, deployable services,
   integration boundaries, data impact, operational risk.
3. **Split recommendation**: for each ordered slice, its stories, included
   behavior, exclusions, dependencies. If not splitting: "All stories stay in
   one spec."
4. **Verdict**: `fits one PR`, `consider splitting`, or `insufficient evidence`,
   a short reason in plain language (name fired rule IDs, or unknown rule IDs
   and their missing evidence), and any material assumptions.

Keep out of the report: cohesion scores, pair comparisons, rule tables,
refinement history, candidate drafts, and the slice prompts. These stay in
context.

Output: the report, the verdict, and (if splitting) the slice prompts.
