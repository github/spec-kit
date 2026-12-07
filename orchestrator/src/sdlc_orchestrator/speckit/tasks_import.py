"""Parse a Spec Kit ``tasks.md`` into tasks and a dependency graph.

The format follows ``templates/commands/tasks.md`` in Spec Kit::

    ## Phase 2: Foundational (Blocking Prerequisites)
    - [ ] T005 [P] Implement auth middleware in src/middleware/auth.py
    - [ ] T014 [US1] Implement UserService in src/services/user.py (depends on T012, T013)

Dependency rules, taken from the template's "Dependencies & Execution Order":

* Shared phases (Setup, Foundational, Polish, ...) block every later phase.
* User-story phases depend on the shared phase before them, not on each
  other, so stories can run in parallel.
* A shared phase after story phases depends on all of those stories.
* Inside a phase, tasks run in order; a run of consecutive ``[P]`` tasks
  shares one predecessor, and the next sequential task waits for all of them.
* ``(depends on T012, T013)`` in a description adds explicit edges.

Ticked checkboxes are reported as ``claimed_done`` only. The format is a
template convention, not a versioned schema, so the parser is tolerant: lines
it cannot read become :class:`ParseIssue` records rather than exceptions.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..ports import ArtifactRef, ImportedTask, ParseIssue, TaskImport

_PHASE_RE = re.compile(r"^##\s+Phase\s+([^:]+):\s*(.+?)\s*$", re.IGNORECASE)
_TASK_RE = re.compile(r"^\s*[-*]\s+\[([ xX])\]\s+(T\d{3,})\b(.*)$")
_LOOSE_TASK_RE = re.compile(r"^\s*[-*]\s+\[[ xX]\]\s+")
_MARKER_RE = re.compile(r"^\s*\[(P|US\d+)\]", re.IGNORECASE)
_DEPENDS_RE = re.compile(r"\(\s*depends\s+on\s+([^)]*)\)", re.IGNORECASE)
_ID_RE = re.compile(r"\bT\d{3,}\b")
# A path has at least one directory and ends in a file with an extension
# (src/models/user.py) or a slash (contracts/), so prose like "and/or" is not
# mistaken for one.
_PATH_RE = re.compile(r"(?<![\w/.-])((?:[\w.-]+/)+(?:[\w-][\w.-]*\.\w+)?)(?![\w/])")
_STORY_TITLE_RE = re.compile(r"\buser\s+story\b", re.IGNORECASE)
_CODE_FENCE_RE = re.compile(r"^\s*(```|~~~)")


@dataclass
class _Phase:
    index: int
    name: str
    story: bool
    tasks: list[str] = field(default_factory=list)


@dataclass
class _Draft:
    external_id: str
    title: str
    phase: int
    parallel: bool
    story: str | None
    explicit: list[str]
    paths: tuple[str, ...]
    line: int
    claimed_done: bool
    deps: list[str] = field(default_factory=list)


def parse_tasks(text: str, source: ArtifactRef) -> TaskImport:
    issues: list[ParseIssue] = []
    phases: list[_Phase] = [_Phase(0, "Unphased", story=False)]
    drafts: dict[str, _Draft] = {}
    in_comment = in_fence = False

    for lineno, raw in enumerate(text.splitlines(), start=1):
        line = raw.rstrip()
        # Skip HTML comments and fenced code: the template keeps sample tasks
        # inside them, and those must never be imported.
        if _CODE_FENCE_RE.match(line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        if in_comment:
            if "-->" in line:
                in_comment = False
            continue
        if line.lstrip().startswith("<!--"):
            in_comment = "-->" not in line
            continue

        phase_match = _PHASE_RE.match(line)
        if phase_match:
            name = phase_match.group(2)
            phases.append(_Phase(len(phases), name, story=bool(_STORY_TITLE_RE.search(name))))
            continue

        task_match = _TASK_RE.match(line)
        if not task_match:
            if _LOOSE_TASK_RE.match(line):
                issues.append(ParseIssue(lineno, "missing_task_id",
                                         "Checkbox line has no task ID (T###); not imported."))
            continue

        checked, task_id, rest = task_match.groups()
        if task_id in drafts:
            issues.append(ParseIssue(lineno, "duplicate_task_id",
                                     f"{task_id} already defined on line {drafts[task_id].line}; "
                                     "later definition ignored."))
            continue

        parallel, story = False, None
        while (marker := _MARKER_RE.match(rest)):
            value = marker.group(1).upper()
            if value == "P":
                parallel = True
            else:
                story = value
            rest = rest[marker.end():]

        explicit: list[str] = []
        for dep_match in _DEPENDS_RE.finditer(rest):
            explicit.extend(_ID_RE.findall(dep_match.group(1)))
        title = _DEPENDS_RE.sub("", rest).strip()
        if not title:
            issues.append(ParseIssue(lineno, "empty_description",
                                     f"{task_id} has no description."))

        drafts[task_id] = _Draft(
            external_id=task_id, title=title, phase=len(phases) - 1,
            parallel=parallel, story=story, explicit=explicit,
            paths=tuple(dict.fromkeys(_PATH_RE.findall(title))),
            line=lineno, claimed_done=checked in "xX",
        )
        phases[-1].tasks.append(task_id)

    # A phase whose title does not say "User Story" still counts as a story
    # phase when every task in it carries a story label.
    for phase in phases:
        if phase.tasks and not phase.story:
            phase.story = all(drafts[t].story for t in phase.tasks)

    _link_within_phases(phases, drafts)
    _link_between_phases(phases, drafts)
    _add_explicit(drafts, issues)
    cycle = _find_cycle(drafts)
    if cycle:
        issues.append(ParseIssue(drafts[cycle[0]].line, "dependency_cycle",
                                 "Dependency cycle: " + " -> ".join(cycle)))

    tasks = tuple(
        ImportedTask(
            external_id=d.external_id, title=d.title,
            phase=phases[d.phase].name, phase_index=d.phase,
            parallel=d.parallel, story=d.story,
            depends_on=tuple(sorted(set(d.deps), key=_id_order)),
            paths=d.paths, line=d.line, claimed_done=d.claimed_done,
        )
        for d in drafts.values()
    )
    return TaskImport(source=source, tasks=tasks, issues=tuple(issues))


def _id_order(task_id: str) -> int:
    return int(task_id[1:])


def _link_within_phases(phases: list[_Phase], drafts: dict[str, _Draft]) -> None:
    for phase in phases:
        barrier: list[str] = []      # what the next task must wait for
        group: list[str] = []        # the current run of [P] tasks
        for task_id in phase.tasks:
            draft = drafts[task_id]
            if draft.parallel:
                draft.deps.extend(barrier)
                group.append(task_id)
            else:
                draft.deps.extend(group or barrier)
                barrier, group = [task_id], []


def _terminals(phase: _Phase, drafts: dict[str, _Draft]) -> list[str]:
    """Tasks in a phase that no other task in the same phase waits for."""
    members = set(phase.tasks)
    waited_on = {dep for t in phase.tasks for dep in drafts[t].deps if dep in members}
    return [t for t in phase.tasks if t not in waited_on]


def _link_between_phases(phases: list[_Phase], drafts: dict[str, _Draft]) -> None:
    populated = [p for p in phases if p.tasks]
    for position, phase in enumerate(populated):
        earlier = populated[:position]
        if not earlier:
            continue
        if phase.story:
            # Wait for the nearest shared phase; sibling stories stay parallel.
            shared = [p for p in earlier if not p.story]
            predecessors = shared[-1:] if shared else []
        else:
            # Wait for the story phases since the last shared phase; with no
            # stories in between, wait for that shared phase itself. (Waiting
            # on both would add edges already implied through the stories.)
            last_shared = max((i for i, p in enumerate(earlier) if not p.story), default=-1)
            stories_since = earlier[last_shared + 1:]
            predecessors = stories_since or earlier[last_shared:last_shared + 1]
        gate = [t for p in predecessors for t in _terminals(p, drafts)]
        members = set(phase.tasks)
        for task_id in phase.tasks:
            draft = drafts[task_id]
            if not any(dep in members for dep in draft.deps):   # phase entry task
                draft.deps.extend(gate)


def _add_explicit(drafts: dict[str, _Draft], issues: list[ParseIssue]) -> None:
    for draft in drafts.values():
        for dep in draft.explicit:
            if dep == draft.external_id:
                issues.append(ParseIssue(draft.line, "self_dependency",
                                         f"{dep} depends on itself; edge ignored."))
            elif dep not in drafts:
                issues.append(ParseIssue(draft.line, "unknown_dependency",
                                         f"{draft.external_id} depends on unknown task {dep}; "
                                         "edge ignored."))
            else:
                draft.deps.append(dep)


def _find_cycle(drafts: dict[str, _Draft]) -> list[str] | None:
    WHITE, GREY, BLACK = 0, 1, 2
    colour = {t: WHITE for t in drafts}
    for start in drafts:
        if colour[start] != WHITE:
            continue
        stack: list[tuple[str, int]] = [(start, 0)]
        path: list[str] = []
        while stack:
            node, i = stack.pop()
            if i == 0:
                colour[node] = GREY
                path.append(node)
            deps = drafts[node].deps
            if i < len(deps):
                stack.append((node, i + 1))
                nxt = deps[i]
                if colour[nxt] == GREY:
                    return path[path.index(nxt):] + [nxt]
                if colour[nxt] == WHITE:
                    stack.append((nxt, 0))
            else:
                colour[node] = BLACK
                path.pop()
    return None
