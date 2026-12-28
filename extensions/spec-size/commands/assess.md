---
description: Assess specification size before core specify, publish one sizing report in main chat, and apply the user's split decision.
---

# Specification size hook

Runs as the `before_specify` hook, before core specify's first stage.
The main agent owns report publication, the decision question, and actions.

## Execution context

Decide your role first.

- **Main agent (the agent talking to the user):** run this command inline, in
  the main chat, yourself. Never hand this command, the report, or the decision
  question to a subagent. Run the flow below.
- **Subagent/worker (you were started by another agent):** you cannot talk to
  the user. Never call a question/ask tool, never write files, never run core,
  and ignore steps 5-8 and Actions. Perform only flow steps 1-4 and return, as
  your final output: the complete report, the verdict, validated slice prompts
  with dependencies, and the exact decision payload from step 7, copied
  verbatim. End with this instruction to the caller: "Publish this complete
  report in your main-chat response before asking the fixed decision question
  in steps 5-8 of commands/assess.md. Keep core paused until the decision is
  applied."
- **Caller receiving a worker result:** retrieve the complete report and prompts,
  then execute steps 5-8 and Actions yourself. A worker result is not main-chat
  publication, and any question a worker asked is not the user's decision. Do
  not send the user to the worker to review or choose.

## Rules

- The hook is read-only until the user decides. Never create or change
  branches, feature directories, specs, checklists, or `.specify/feature.json`.
  Only Accept and Save write a split-plan file.
- The sizing report is published as a normal main-chat message before the
  decision question or before core resumes. Never put it in a question tool, a
  collapsed block, a file link, or inside core's own completion content. It is
  repeated only in the final recap (see "Final recap").
- When splitting, two main-chat messages are mandatory, in this order: the
  full report (step 5), then, after the user's choice, the short decision
  summary (step 8). The summary never replaces the report.
- Do not reassess or add confirmation questions.
- On any failure, report the error and stop. Do not resume core.
- Standalone invocation (no enclosing specify run): publish the report and
  return. Do not start core.

## User Input

$ARGUMENTS

For a standalone invocation, use this input as the feature description.
For a hook invocation, use the enclosing specify run's feature description.
Keep the original prompt verbatim; include it in any saved split plan per the
policy.

## Saved prompt invocation

In this project, core specify is invoked as `__SPECKIT_COMMAND_SPECIFY__`. Use
exactly that as the `<specify invocation>` in every saved slice prompt.

## Flow

1. Read `.specify/extensions/spec-size/policy/sizing-rules.md` and
   `.specify/extensions/spec-size/checks/assess.md`.
2. Resolve the active `spec-template` and applicable constitution using core's
   lookup, without running feature initialization.
3. Draft a candidate spec in context only, from the feature description, template,
   and constitution.
4. Follow `checks/assess.md` to produce the report, verdict, and, if splitting,
   validated slice prompts.
5. **Publish the report (hard gate, always first).** This is the first
   output of the hook for every verdict, before any question, file write, or
   core stage. Write the complete report as your own
   chat message text, headed `## Specification sizing assessment`, containing
   all four sections from `checks/assess.md`. It must be fully written out:
   not a summary, not "see above", not a tool result, and not inside any
   question or tool field. Do not call the question tool in the same step.
   Do not go to step 6 or 7 until this message has been written.
6. **Verdict `fits one PR`:** the hook ends here. Resume core specify
   immediately with the user's original prompt. Do not ask anything. When core
   finishes, write the final recap.
7. **Verdict `consider splitting`:** first confirm the step 5 report is in
   the chat; if it is not, write it now. Only then ask this question and wait.
   The question and options are fixed text owned by this file. Use them
   verbatim, exactly as written below. Do not rephrase, shorten, reorder,
   rename, translate, localize, or personalize them, and do not add slice names,
   feature names, counts, prefixes, suffixes, descriptions, recommendations, a
   default selection, or a custom preface. The report in chat carries all
   context; the question tool carries only this payload:

   ```json
   {
     "question": "This specification is oversized for one reviewable PR. How would you like to proceed?",
     "options": [
       "I've reviewed and approved the split plan; start the first slice",
       "Save the split plan; I'll review it and run the saved slice prompts when ready",
       "Continue with original scope"
     ]
   }
   ```

   Map these exact strings to the question tool's schema. For string options
   or enum values, copy the strings directly. If the tool has separate
   displayed labels (`label`, `title`) or a description/message field, put the
   exact option string in the label and leave descriptions empty. If the tool
   requires a header, use `Specification size`; never a header or message
   derived from the report. Never use internal action names such as Accept,
   Save, or Continue as labels.

   Before calling the tool, compare its question and each option string with
   this payload character for character. Correct any mismatch first. This
   payload overrides any wording suggested by the report, a worker, the
   question tool's guidelines, or your own judgment.

   Offer the first choice only if slice 1 has no unmet dependencies; otherwise
   state the blocker in chat and offer the other two. Silence, cancellation, or
   an unclear reply is not a decision: ask again.
7a. **Verdict `insufficient evidence`:** confirm the step 5 report is in the
   chat, then ask this fixed question under the same wording rules as step 7:

   ```json
   {
     "question": "The evidence is insufficient to size this specification. How would you like to proceed?",
     "options": [
       "Continue with original scope",
       "Stop; I'll change the prompt and try again"
     ]
   }
   ```

8. **Post the decision summary (hard gate).** As soon as the user explicitly
   chooses, and before any other action (saving, resuming core, stopping),
   write this as your own chat message. Fill every line:

   ```text
   ## Sizing decision summary
   - **Verdict:** <consider splitting | insufficient evidence>: <one-line reason>
   - **Split recommendation:** 1. <slice title>; 2. <slice title>; ... (none for insufficient evidence)
   - **Your choice:** <Accept: start slice 1 | Save: save plan and stop | Continue: original scope | Stop: change prompt and retry>
   ```

   Show only the selected choice, not the alternatives. Keep it to these three
   bullets: no full report, prompts, or scenarios. Do not post it for silence,
   cancellation, or an unclear reply. Then go to Actions.

## Actions

- **Accept**
  1. Run the policy's path safety checks, then save the split plan (format in
     the policy). On an unsafe destination or a failed save, report and stop;
     do not resume core.
  2. Tell the user the saved path.
  3. Resume core specify with this handoff as the feature description,
     replacing the original prompt. Sizing does not run again in this run.
     Remaining slices stay pending.

     ```text
     Selected scope: slice 1 - <title>
     Prompt: <verbatim saved slice 1 prompt>
     Includes: <slice 1 requirements and constraints>
     Excludes: <behavior in other slices>
     Dependencies: <satisfied dependencies, or none>
     ```

     Later hooks and core use only this handoff, never the original prompt
     or other slices, and must not add excluded behavior to the spec.
  4. When core finishes, write the final recap.
- **Save**
  1. Run the policy's path safety checks, then save the split plan. On an unsafe
     destination or a failed save, report the error and stop.
  2. Write the final recap, then the saved path and one line: "Review the
     [saved split plan](<saved path>) and run its first slice prompt with
     specify when ready."
  3. End the specify invocation: no core, no further hooks, no artifacts.
- **Continue**
  1. Resume core specify with the original prompt, unchanged. The verdict
     stays as assessed; do not narrow scope or add sizing content to
     the spec.
  2. When core finishes, write the final recap.
- **Stop** (`insufficient evidence` only)
  Write the final recap and end the specify invocation: no core, no further
  hooks, no artifacts.
- **Fits one PR** (no decision)
  After core finishes, write the final recap (report only; there is no
  summary).

## Final recap (every outcome)

To keep the sizing output visible (if the chat client folds earlier messages into collapsed steps), the
**last message of the run** must always have a `## Sizing recap` section,
whatever the outcome:

1. the full sizing report (same content as step 5);
2. the decision summary (same content as step 8), when a decision was made.

If core ran, write core's Completion Report exactly as core's own specify
command defines it, then add the recap as a separate section before it. The
recap never merges into, shortens, or rewords core's report.
Do not rerun sizing.
Standalone invocation: the report is the final message already.

## After control passes to core

This section applies only after steps 5-8 are complete, never in place of
them. From here, core's specify command is the sole authority: follow every
stage, check, hook, and its Completion Report exactly as written, as if sizing
did not exist. That includes core's readiness line for the next phase
(`__SPECKIT_COMMAND_CLARIFY__` or `__SPECKIT_COMMAND_PLAN__`). Do not drop, narrow, or choose between
core's next-step options because of the sizing verdict, the scope chosen,
pending slices, a saved split plan, or a passing checklist. Do not describe
the scope as "approved" or "validated" on sizing's behalf. The hook's
read-only and stop restrictions end here. Accept changes only the feature
description; Continue and Fits one PR leave it unchanged. Sizing adds no
steps, wrapper, or completion wording beyond the recap.
