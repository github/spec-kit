# Feature Specification: `specify mcp` command

**Feature Branch**: `feature-012-specify-mcp`

**Created**: 2026-12-08

**Status**: Draft

**Input**: User description: "Create the specification for the `specify mcp` command hierarchy"

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Connect a local client and discover tools (Priority: P1)

A user connects a local MCP client to Specify and discovers which operations it can call.

**Why this priority**: The client needs a reliable connection and an accurate tool list before it can inspect a project.

**Independent Test**: Launch `specify mcp` from a directory without a project, initialize a client session, discover tools, and request version information.

**Acceptance Scenarios**:

1. **Given** a local MCP client, **When** it launches `specify mcp`, **Then** it can initialize a session with server name `specify` over standard input and output. Standard output carries only protocol messages, with no banner, startup text, or logs.
2. **Given** an initialized session, **When** the client discovers tools, **Then** it sees exactly four first-class tools (`specify_version`, `specify_artifact_list`, `specify_artifact_info`, `specify_workflow_list`) and three generic tools (`specify_list_commands`, `specify_describe_command`, `specify_run_command`).
3. **Given** no project or network access, **When** the client calls `specify_version` without arguments, **Then** it receives the local CLI version, runtime, host system, and capability values as a direct structured result.

### User Story 2 - Inspect artifacts and installed workflows (Priority: P1)

A project contributor uses a local client to see what artifacts and workflows are available without changing or executing them.

**Why this priority**: A contributor can verify what a project contains and where an effective artifact comes from before acting.

**Independent Test**: Use two isolated projects, with multiple artifacts, an artifact with multiple contributions, and a workflow registry containing both valid and invalid entries. Exercise explicit project selection, artifact pagination, and workflow truncation.

**Acceptance Scenarios**:

1. **Given** a project-scoped call with no `project_directory`, **When** the client lists or inspects project data, **Then** the launch directory is used. An explicit absolute directory selects that project for the call; a relative directory or a directory without a Spec Kit project is rejected.
   After schema validation, a relative directory produces `invalid_project_directory` and a non-project produces `not_a_spec_kit_project`. The artifact tools include the directory in `details.project_directory`; `specify_workflow_list` returns an empty `details` object for both errors.
2. **Given** more artifact entries than the requested page size, **When** the client calls `specify_artifact_list`, **Then** it receives `rows`, `next_cursor`, and `truncated`. It can pass the returned `next_cursor` to retrieve the next page while `truncated` is true.
   With a valid cursor at or beyond the end, the result is `{"rows":[],"next_cursor":null,"truncated":false}`.
3. **Given** a composed artifact, **When** the client calls `specify_artifact_info` with a bare identifier or `kind:name`, optionally supplying `kind`, **Then** it receives the artifact and its complete composition stack. A missing or ambiguous match produces a tool error rather than choosing an unrelated artifact.
4. **Given** a workflow registry with valid and malformed entries, **When** the client calls `specify_workflow_list`, **Then** it receives workflow and warning items in registry order. The requested limit counts both kinds of item; `truncated` indicates omissions and there is no continuation cursor.
5. **Given** a selected project with no workflow registry, **When** the client lists installed workflows, **Then** it receives an empty, untruncated result. An unreadable or corrupt registry or unsafe workflow storage produces a tool error rather than an empty success.
6. **Given** the server was launched from one project and `SPECIFY_INIT_DIR` points to another, **When** the client lists workflows without `project_directory`, **Then** it gets the launch project's inventory, even if the server process's current directory has changed since launch.

### User Story 3 - Use the limited generic interface and handle failures (Priority: P2)

A client author can distinguish the one supported generic command from the first-class inventory and handle invalid requests without parsing normal output as an error.

**Why this priority**: Discovering a first-class tool does not mean its CLI command is supported by the generic runner.

**Independent Test**: List, describe, and run `version` through the generic tools, then try an unsupported command and send an invalid input to a first-class tool.

**Acceptance Scenarios**:

1. **Given** a connected client, **When** it lists generic commands or describes `version`, **Then** the inventory contains only `version`, described as read-only, with no arguments, and with JSON output.
2. **Given** a generic request to run `version`, **When** the CLI command succeeds, **Then** the client receives the direct structured result of `specify version --json`, not a universal success wrapper.
3. **Given** any command name other than exactly `version`, **When** the client requests a generic description or run, **Then** it receives `unavailable_command` and the supported-command list; the requested command does not run.
4. **Given** an unexpected argument or an invalid schema value, **When** a first-class tool is called, **Then** it returns a text-only validation error with no structured content. A request that passes input validation but fails during the operation returns a structured tool error.
5. **Given** the generic runner encounters a CLI failure, **When** the CLI supplies a valid structured error, **Then** the runner preserves that error's code, message, and details. If the child cannot launch, either stream is invalid UTF-8, output is malformed or mixed across streams, or valid JSON does not match the expected success or failure schema, the client receives sanitized `adapter_internal_error` with a machine-readable `details.reason` rather than raw output or a partial success.
   The adapter error sets `details.command` to `version`. Its `reason` is `process_launch_failed`, `invalid_utf8`, or one of `mixed_success_output`, `invalid_success_output`, `invalid_success_payload`, `mixed_failure_output`, `invalid_failure_output`, and `invalid_failure_payload`. Mixed output means non-whitespace on the unexpected stream; invalid output means the expected stream does not contain a JSON object; an invalid payload is an object that fails schema validation.

### Edge Cases

- Artifact kinds are `command`, `template`, `script`, and `hook`. Artifact lookup by contribution is not exposed as `specify_artifact_lookup`.
- After input-schema validation, `specify_artifact_info` reports `invalid_artifact_identifier` for a malformed identifier, `unknown_artifact` for a missing named artifact, `unknown_hook` for a missing hook, and `ambiguous_artifact` for a name matching multiple kinds. These errors include the supplied value in `details.identifier`.
- Both list tools default to 100 entries and accept 1 through 1,000. Artifact listing provides a cursor; workflow listing requires a larger limit to see more entries, up to the same maximum.
- Artifact cursors are zero-based offsets into the current inventory, not snapshot tokens. A cursor must be a string of 1 to 20 ASCII decimal digits with no leading zero except `0` itself; omitting it starts at offset zero.
- Artifact and workflow responses over the 1 MiB limit are replaced with the retryable `response_too_large` error, even when the original response was itself an error. In that replacement's `details`, artifact list reports `max_bytes` and `requested_limit`, artifact info reports `max_bytes`, and workflow list returns an empty object. The limit applies to the serialized tool response, counting both the structured data and its compatibility text copy, with space reserved for protocol overhead. A page can therefore exceed the limit even if its structured data alone is under 1 MiB. A list caller can retry with a smaller limit.
- Workflow warnings for malformed entries use `invalid_registry_entry` and identify the skipped workflow. Registry read failures and unsafe storage use `workflow_registry_read_failed` and `unsafe_workflow_storage`, respectively.
- First-class version errors contain `code`, `message`, and `details`; artifact and workflow operation errors also contain `retryable`. The first-class tools reject invalid operation results with `invalid_operation_result` and sanitize unexpected operation failures as `internal_error`. Neither is reported as a success.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: Specify MUST expose `mcp` as a standalone experimental command, with no subcommands or transport-selection options. It MUST serve local clients over standard input and output only, reserving standard output for protocol messages.
- **FR-002**: Tool discovery MUST expose exactly the seven tools listed in User Story 1. All exposed operations MUST be local and read-only; the server MUST NOT expose arbitrary command execution, project mutation, installation, updates, or workflow execution.
- **FR-003**: `specify_version` MUST accept no arguments and return `cli_version`, `runtime`, `system`, and `features` without requiring a project.
- **FR-004**: Project tools MUST use the launch directory when no `project_directory` is supplied and accept a valid absolute project directory otherwise. Invalid directories and directories without a Spec Kit project MUST produce tool errors.
- **FR-005**: `specify_artifact_list` MUST return a bounded artifact page with `rows`, `next_cursor`, and `truncated`. `specify_artifact_info` MUST resolve one artifact by identifier and optional kind and return its complete composition stack, or report an invalid, unknown, or ambiguous match.
- **FR-006**: `specify_workflow_list` MUST return ordered `items` and `truncated`, including installed workflow records (ID, name, version, nullable description, and enabled state) and skipped-entry warnings. It MUST use the launch directory captured at startup when no explicit directory is supplied, ignoring `SPECIFY_INIT_DIR` and later current-directory changes. It MUST NOT load custom steps, fetch catalogs, repair files, or run workflows. It MUST distinguish an absent registry from a failed or unsafe read.
- **FR-007**: `specify_list_commands`, `specify_describe_command`, and `specify_run_command` MUST limit generic access to `version`. The runner MUST invoke the canonical CLI from the server's installation in a separate process using the server's interpreter, without a shell or a `specify` lookup on `PATH`. The launch directory MUST NOT replace the installed worker. The runner MUST expose the direct canonical CLI JSON result or a structured tool error, and MUST reject other commands without dispatching them.
- **FR-008**: First-class tools MUST reject invalid inputs before the operation with text-only validation errors. Operation failures MUST be marked as tool errors and use the structured error fields described above. Oversized artifact and workflow responses MUST return a retryable error rather than partial data.

### Key Entities *(include if feature involves data)*

- **Tool inventory**: Four first-class tools and three generic tools. The generic command inventory is a separate list containing only `version`.
- **Project selection**: An explicit absolute project directory or the server launch directory used for a project-scoped request.
- **Artifact page and composition stack**: A page of artifact inventory with continuation information, or the ordered contributions to one selected artifact.
- **Installed workflow inventory**: Ordered workflow and warning items with an indication that some items were omitted.
- **Tool outcome**: A structured result, structured operation error, or text-only input error.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: A local client initializes and discovers exactly seven tools outside a project, with zero non-protocol output on standard output, and obtains a version report without accessing the network.
- **SC-002**: In a fixed project with more artifacts than fit in one page, following continuation cursors retrieves every expected artifact exactly once; inspecting a selected artifact returns all of its expected contributions.
- **SC-003**: A workflow fixture containing valid and malformed entries preserves their order and reports truncation whenever the limit omits items. The listing changes zero project files and executes zero workflows.
- **SC-004**: A client can distinguish all three tested failure classes: an unsupported generic command, invalid first-class arguments, and an operation failure. None returns a success result.

## Assumptions

- This documents the current experimental surface, not proposed tools or the full CLI command inventory. Remote transports and host-specific configuration are out of scope.
- The server uses the local process's filesystem access. Project selection and project filesystem checks do not provide operating-system isolation.
- Acceptance cases use isolated project fixtures and controlled local clients.
