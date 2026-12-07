from __future__ import annotations

import textwrap

from sdlc_orchestrator.ports import ArtifactRef
from sdlc_orchestrator.speckit.tasks_import import parse_tasks

SRC = ArtifactRef(path="specs/001/tasks.md", kind="tasks", sha256="0" * 64, size=0, feature="001")

TEMPLATE_SHAPED = textwrap.dedent("""\
    # Tasks: Portal

    <!--
    - [ ] T900 Sample task that must never be imported
    -->

    ## Phase 1: Setup (Shared Infrastructure)

    - [ ] T001 Create project structure
    - [ ] T002 [P] Configure linting in pyproject.toml
    - [ ] T003 [P] Configure CI in .github/workflows/ci.yml

    ## Phase 2: Foundational (Blocking Prerequisites)

    - [ ] T004 Create base models in src/models/base.py

    ## Phase 3: User Story 1 - Sign up (Priority: P1)

    - [ ] T010 [P] [US1] Contract test in tests/contract/test_signup.py
    - [ ] T011 [P] [US1] Create User model in src/models/user.py
    - [X] T012 [US1] Implement SignupService in src/services/signup.py (depends on T010, T011)

    ## Phase 4: User Story 2 - Log in (Priority: P2)

    - [ ] T020 [US2] Implement LoginService in src/services/login.py

    ## Phase 5: Polish & Cross-Cutting Concerns

    - [ ] T030 Update docs/quickstart.md

    ```text
    - [ ] T999 Example inside a code fence
    ```
    """)


def _by_id(result):
    return {t.external_id: t for t in result.tasks}


def test_imports_every_real_task_and_skips_samples():
    result = parse_tasks(TEMPLATE_SHAPED, SRC)
    assert list(_by_id(result)) == ["T001", "T002", "T003", "T004", "T010", "T011", "T012", "T020", "T030"]
    assert result.issues == ()


def test_markers_story_paths_and_claimed_done():
    t = _by_id(parse_tasks(TEMPLATE_SHAPED, SRC))
    assert t["T002"].parallel and t["T002"].story is None
    assert t["T011"].parallel and t["T011"].story == "US1"
    assert t["T011"].paths == ("src/models/user.py",)
    assert t["T012"].title == "Implement SignupService in src/services/signup.py"
    # A ticked box is only a claim; it is reported, never trusted as state.
    assert t["T012"].claimed_done is True
    assert t["T001"].claimed_done is False
    assert t["T010"].phase == "User Story 1 - Sign up (Priority: P1)"


def test_dependencies_follow_template_rules():
    t = _by_id(parse_tasks(TEMPLATE_SHAPED, SRC))
    assert t["T001"].depends_on == ()
    # A run of [P] tasks shares the preceding sequential task.
    assert t["T002"].depends_on == ("T001",)
    assert t["T003"].depends_on == ("T001",)
    # Foundational waits for all of Setup's last tasks.
    assert t["T004"].depends_on == ("T002", "T003")
    # Story phases wait for Foundational, not for each other.
    assert t["T010"].depends_on == ("T004",)
    assert t["T020"].depends_on == ("T004",)
    # Sequential task after a [P] group waits for the whole group.
    assert t["T012"].depends_on == ("T010", "T011")
    # Polish waits for every story's terminal tasks.
    assert t["T030"].depends_on == ("T012", "T020")


def test_and_or_prose_is_not_a_path():
    doc = "## Phase 1: Setup\n- [ ] T001 Decide and/or document in docs/adr/ and src/app.py\n"
    (task,) = parse_tasks(doc, SRC).tasks
    assert task.paths == ("docs/adr/", "src/app.py")


def test_story_phase_detected_from_labels_when_title_does_not_say_so():
    doc = textwrap.dedent("""\
        ## Phase 1: Setup
        - [ ] T001 Init
        ## Phase 2: Billing
        - [ ] T002 [US1] Invoice
        ## Phase 3: Reports
        - [ ] T003 [US2] Report
        """)
    t = _by_id(parse_tasks(doc, SRC))
    assert t["T003"].depends_on == ("T001",)


def test_reports_bad_lines_instead_of_raising():
    doc = textwrap.dedent("""\
        ## Phase 1: Setup
        - [ ] Create project without an ID
        - [ ] T001 First
        - [ ] T001 Duplicate
        - [ ] T002 Second (depends on T077)
        - [ ] T003 Third (depends on T003)
        - [ ] T004 [P]
        """)
    result = parse_tasks(doc, SRC)
    codes = [i.code for i in result.issues]
    assert codes == ["missing_task_id", "duplicate_task_id", "empty_description",
                     "unknown_dependency", "self_dependency"]
    t = _by_id(result)
    assert set(t) == {"T001", "T002", "T003", "T004"}
    assert t["T002"].depends_on == ("T001",)        # the unknown edge is dropped
    assert t["T003"].depends_on == ("T002",)        # the self edge is dropped


def test_detects_dependency_cycles():
    doc = textwrap.dedent("""\
        ## Phase 1: Setup
        - [ ] T001 A (depends on T002)
        - [ ] T002 B
        """)
    result = parse_tasks(doc, SRC)
    assert [i.code for i in result.issues] == ["dependency_cycle"]
    assert "T001" in result.issues[0].message and "T002" in result.issues[0].message


def test_empty_document_yields_no_tasks():
    result = parse_tasks("", SRC)
    assert result.tasks == () and result.issues == ()


def test_tasks_before_any_phase_heading_are_kept_in_order():
    doc = "- [ ] T001 One\n- [ ] T002 Two\n"
    t = _by_id(parse_tasks(doc, SRC))
    assert t["T001"].phase == "Unphased"
    assert t["T002"].depends_on == ("T001",)
