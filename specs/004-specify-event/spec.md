# Feature Specification: `specify event` command hierarchy

**Feature Branch**: `feature-004-specify-event`

**Created**: 2026-12-08

**Status**: Draft

**Input**: User description: "Create the specification for the `specify event` command hierarchy"

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Run a named event handler (Priority: P1)

A coding agent or project maintainer invokes a named handler from the project directory and receives its output and result.

**Why this priority**: Running a single named handler is the purpose of the event command.

**Independent Test**: Invoke `event run` in a fixture project with a handler that reports its working directory, received arguments, and input.

**Acceptance Scenarios**:

1. **Given** a runnable handler and a valid UTF-8 payload piped to the command, **When** the caller supplies the handler and event names, **Then** one handler runs from the current project directory with its declared arguments, receives the payload on standard input, and returns its ordinary output without an agent-specific wrapper.
2. **Given** terminal input rather than a pipe, **When** the caller invokes a handler, **Then** it receives `{}` without waiting for terminal input. An empty pipe instead passes empty input.
3. **Given** a handler that succeeds or returns a nonzero status, **When** it completes, **Then** the CLI returns its exit status and forwards its standard output; handler standard error is forwarded for nonzero exits.

### User Story 2 - Resolve the intended handler without running an ineligible one (Priority: P2)

A maintainer can predict which handler definition will be used and can distinguish a skipped event from a handler failure.

**Why this priority**: Event delivery should not run a disabled extension or an out-of-project script, and a missing handler should not block the caller.

**Independent Test**: Use fixture commands with overlapping definitions, a disabled extension, a missing script, and a script reference whose resolved path is outside the project.

**Acceptance Scenarios**:

1. **Given** competing definitions for a command, **When** the caller invokes it, **Then** an eligible installed extension's declared command is preferred, followed by the extension-directory fallback, project core templates, and bundled or source-checkout core templates, in that order.
   Within either extension tier, the first match in ascending extension ID order wins, even when another matching extension has a higher contribution priority.
2. **Given** a selected definition with a compatible script for the project's configured script type, **When** it is run, **Then** the selected script and its declared arguments are used. When no recognized project script type is configured, selection starts with the host default.
3. **Given** a command available only from a disabled extension, no matching definition, or a definition with no runnable project-contained script, **When** invoked, **Then** no handler runs, the command reports a warning, and it exits with status `0`.
4. **Given** an invalid project policy or a symlinked project-policy entry point that is disallowed, **When** the caller requests execution, **Then** it fails before invoking any handler.

### User Story 3 - Bound input and execution time (Priority: P3)

An event caller can supply a time budget and receives a predictable failure when the input is invalid or the handler cannot finish.

**Why this priority**: Bad payloads and stalled handlers should not leave callers waiting indefinitely or obscure the result.

**Independent Test**: Use a fixture handler with controlled output and duration, and submit valid, oversized, and invalidly encoded payloads.

**Acceptance Scenarios**:

1. **Given** a UTF-8 payload at the supported limit, **When** supplied to a runnable handler, **Then** it is accepted. A payload one byte over 1 MiB or invalid UTF-8 is rejected on standard error with exit status `1` before the handler runs.
2. **Given** a runnable handler, **When** the caller supplies a timeout in seconds, **Then** that timeout is used. Omitting it uses 120 seconds.
3. **Given** a handler that exceeds its timeout or cannot be launched, **When** the caller invokes it, **Then** the command reports the failure on standard error and returns exit status `2`.
   A timeout discards any partial handler stdout and stderr; only the timeout diagnostic is emitted.

### Edge Cases

- A Python handler prefers the project's `.venv/bin/python`, then `.venv/Scripts/python.exe` if present, then `python3` or `python` on `PATH` in that order. On Windows, a PATH candidate that cannot run is skipped. If no PATH candidate qualifies, the handler uses the interpreter running Specify, or tries `python3` if its path is unavailable.

- `event run` uses the current directory, not a project selected by `SPECIFY_INIT_DIR`. Missing project policy is accepted; invalid policy is not.
- The event name is a required positional argument, but direct invocation selects the handler by command name, not by an event subscription or matcher.
- The requested script variant comes from the project's saved script type (`sh`, `ps`, or `py`). If the selection is absent, unreadable, or unsupported, the request defaults to PowerShell on Windows or Shell on Unix-like hosts.
- A pipe is input even when empty. Piped data must be UTF-8 but need not be valid JSON; the handler decides how to interpret it.
- The handler receives UTF-8 input, and both of its output streams are decoded as UTF-8 regardless of the host locale. Invalid UTF-8 in either output stream produces an execution diagnostic on standard error and exit status `2`, without forwarding captured handler output.
- Limits count encoded bytes rather than characters. A non-ASCII payload may exceed the limit even when its character count is below it.
- Oversized or invalid UTF-8 piped input is rejected before project policy is checked.
- A Shell handler runs directly on POSIX. On Windows, it uses `bash` when available, then `sh`; if neither is found, it attempts to launch the script directly.
- An unreadable definition, unavailable script variant, missing launcher where required, or script path resolving outside the project can leave no runnable handler. A PowerShell handler uses `pwsh` if available, then `powershell` if `pwsh` is absent; if neither is available, no handler runs. A warning and exit status `0` in that case indicate a no-op, not successful handler execution.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: `specify event` MUST expose `run` with required positional command and event names and an optional positional timeout in seconds, defaulting to 120. The command name MUST identify the requested handler.
- **FR-002**: `run` MUST use the current directory as the project context and the handler's working directory. It MUST allow missing policy configuration but reject malformed or disallowed project policy before running the handler.
- **FR-003**: `run` MUST accept piped UTF-8 input up to and including 1 MiB and forward it as text, including an empty pipe. It MUST use `{}` for terminal input and MUST reject oversized or invalid UTF-8 input with a diagnostic on standard error and status `1`.
- **FR-004**: Command lookup MUST prefer an eligible installed extension's declared command, then the extension-directory fallback, then project core definitions, and finally bundled or source-checkout core definitions. Both extension lookup paths MUST skip disabled extensions and choose the first match in ascending extension ID order, independently of contribution priority. Once an existing matching definition is selected, an unusable script MUST NOT trigger a search for a lower-precedence definition; `run` takes the no-handler warning path and exits `0`.
- **FR-005**: Script selection MUST use the requested variant if declared. Otherwise it MUST try the host-default shell, the other shell, then Python, in that order. An explicit Python request with no Python variant MUST try only the host-default shell. Once a variant is selected, its declared arguments are used; a missing script file does not trigger another selection. For every runtime, relative script references MUST resolve from `.specify/` for core commands or from the installed extension directory for extension commands. An extension may reference a core script inside the project. A script reference that is absolute or resolves outside the project MUST NOT be run.
- **FR-006**: When no matching command or runnable script is found, `run` MUST warn and return `0` without executing a handler.
- **FR-007**: For a completed handler, `run` MUST forward nonempty standard output without an integration-specific envelope and propagate the exit status. It MUST forward handler standard error on nonzero exit and suppress it on exit `0`.
- **FR-008**: `run` MUST apply the selected timeout and report timeout or execution errors on standard error with exit status `2`.

### Key Entities *(include if feature involves data)*

- **Event invocation**: A command name, event name, optional timeout, and input payload supplied by the caller.
- **Handler definition**: A project or bundled command definition that names a runnable script variant and its arguments.
- **Execution outcome**: Handler output and exit status, a warned no-op, or a reported input, policy, or execution failure.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: In all three input modes (nonempty pipe, empty pipe, and terminal), the fixture handler receives exactly the expected text in one invocation.
- **SC-002**: None of the disabled-only, missing, or out-of-project handler fixtures executes a handler, and each returns a distinguishable warning and exit status `0`.
- **SC-003**: The payload at the 1 MiB boundary is accepted, while both rejection fixtures (one byte over the limit and invalid UTF-8) stop before execution and return status `1`.
- **SC-004**: In the success, nonzero handler exit, timeout, and launch failure cases, the caller can distinguish all four outcomes from the expected output, diagnostics, and status.

## Assumptions

- This is a baseline for the existing CLI command, not a proposal to change behavior. Native event configuration, automatic dispatch, event matchers, and agent-specific output envelopes are out of scope.
- Callers start execution from the intended project directory and use locally available handlers. Acceptance cases use inert fixtures and require no network access.
