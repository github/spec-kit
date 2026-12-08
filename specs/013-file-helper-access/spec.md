# Feature Specification: FileHelper Access for Specify Commands

**Feature Branch**: `feature-013-file-helper-access`

**Created**: 2026-12-08

**Status**: Draft

**Input**: User description: "Create the specification for the FilHelper and the key requirement that all commands should use it for file access"

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Apply one filesystem boundary across commands (Priority: P1)

A contributor can rely on the same file access rules regardless of which Specify command operates on their files.

**Why this priority**: Validating project policy at command entry is not enough if a delegated operation later bypasses it.

**Independent Test**: Trace filesystem access from every registered command, including delegated routines. In representative fixtures for each access class, deny an operation at the helper boundary and verify that the command reports the failure without retrying through another route.

**Acceptance Scenarios**:

1. **Given** any Specify command that inspects, reads, creates, changes, moves, or deletes files or directories, **When** it performs that access itself or delegates it to Specify-owned code, **Then** the access goes through FileHelper under the appropriate root. A command that needs no filesystem access does not create a helper just to satisfy this rule.
2. **Given** a command that accesses multiple independent locations, such as a project and a separate source or output directory, **When** it performs the work, **Then** it uses a helper for each established boundary rather than broadening the project root. Neither the command nor delegated code bypasses a helper rejection.
3. **Given** a shared operation exposed through both CLI and MCP, **When** either adapter invokes it, **Then** both routes apply the same filesystem access and policy rules while retaining their own result and error formats.

---

### User Story 2 - Honor project link policy on every access (Priority: P1)

A project owner chooses whether commands may follow contained symbolic links, without authorizing access outside the selected root.

**Why this priority**: An opt-in to contained links must neither weaken containment nor carry over to an unrelated command invocation.

**Independent Test**: Run the same project operation with missing policy, explicit deny, explicit allow, and malformed policy. Repeat it in the same process after changing the policy and test both contained and external paths.

**Acceptance Scenarios**:

1. **Given** a project selected by the command's existing rules, **When** a project-scoped operation starts, **Then** it uses the current persisted policy. Missing configuration or a missing setting defaults to deny. Malformed, unreadable, or nonboolean policy fails before dependent project access or mutation.
2. **Given** a normal path, a contained link, and an external link below the root, **When** a caller accesses them, **Then** the normal path is usable, the contained link is usable only with opt-in and when the operation permits it, and the external target is never traversed. Unrelated links do not block access.
3. **Given** a request to initialize or reinitialize a project, **When** it succeeds, **Then** `specify init --allow-symlinks` records permission for supported contained links, and init without the flag records deny. Neither setting permits links in the project-policy bootstrap path or in managed metadata that expressly requires deny mode.

---

### User Story 3 - Keep file mechanics separate from command decisions (Priority: P2)

A maintainer can reuse safe filesystem primitives without moving rules about project contents or ownership into FileHelper.

**Why this priority**: Commands should share filesystem safety without changing which files they choose, preserve, replace, or restore.

**Independent Test**: Exercise exclusive creation, atomic write, in-place update, and recursive deletion with ordinary paths and link fixtures. Verify that the caller selects the primitive, handles failures, and applies its own rollback policy.

**Acceptance Scenarios**:

1. **Given** an existing file, **When** a caller requests exclusive creation or a no-replace move at that destination, **Then** the operation fails without clobbering it. When the caller requests replacement, FileHelper applies the selected write semantics without deciding whether the file is eligible for replacement.
2. **Given** a recursive deletion request, **When** the selected tree contains a denied link or an unsupported filesystem entry, **Then** validation fails before removal begins. With supported links allowed, the operation removes link entries without recursing into or deleting their targets through those links.
3. **Given** a missing path, a policy rejection, or an I/O failure, **When** FileHelper encounters it, **Then** it reports the distinction to the caller. The caller owns diagnostics and recovery; FileHelper does not print, exit, skip denied access, or decide how to roll back a command.

### Edge Cases

- Relative operation paths are rooted at the established boundary, not at the process's current directory. Absolute paths must be within that boundary. Operation-path traversal and followed link paths that escape the root are rejected. An explicitly trusted root alias is not treated as a link below the boundary.
- Allow mode does not make dangling or cyclic links readable, authorize Windows junctions below the root, or make special filesystem objects eligible for ordinary file operations. Deleting an allowed leaf link does not follow its target, even if the target is missing or outside the root. The established root itself cannot be deleted through the helper.
- A missing-directory probe may return absence; permission errors, forbidden paths, and wrong object types must not be reported as absence.
- Projectless commands do not load unrelated project policy. If they need file access, they still use FileHelper with an appropriate non-project boundary. Existing project-selection rules, including any overrides or ancestor discovery, are not changed by this specification.
- Atomic replacement is not crash durability or command-wide rollback. An in-place write can leave partial content if writing fails. FileHelper is not a sandbox for externally executed code.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: Every Specify command MUST route all Specify-owned filesystem access through FileHelper, including access in delegated operations, metadata and existence checks, enumeration, staging, and cleanup. Direct command-level filesystem access, equivalent parallel implementations, and fallback after helper rejection MUST NOT bypass this requirement. Native filesystem primitives used to implement FileHelper and narrowly scoped trusted-root establishment are not alternate command access paths.
- **FR-002**: Each helper MUST have a fixed trusted directory root and link policy for that operation. Command and application code MUST pass the appropriate helper to delegated consumers, establish separate boundaries for independent roots, and release helper resources when the operation ends.
- **FR-003**: FileHelper MUST enforce containment and distinguish deny mode from opt-in access through supported contained links. It MUST reject unsupported path forms, object types, and policy violations without silently retrying with weaker checks.
- **FR-004**: A project operation MUST obtain its policy from the selected project for each invocation, default to deny only when the configuration or setting is absent, and reject invalid or unreadable configuration. Policy bootstrap and explicitly deny-only managed metadata MUST use deny-mode FileHelper access regardless of the general project setting.
- **FR-005**: Specify MUST expose a command-line opt-in to project link handling only through `specify init --allow-symlinks`. Successful init MUST persist a literal boolean, with deny recorded when the flag is omitted. Other commands MUST NOT override project link policy.
- **FR-006**: FileHelper MUST support scoped file and directory operations, including reads, enumeration, creation, updates, no-replace movement, and deletion. It MUST distinguish exclusive creation, atomic replacement, and in-place updates where the caller requires those different effects. Recursive deletion MUST preflight the selected tree and MUST NOT follow descendant links.
- **FR-007**: Callers MUST retain responsibility for root and artifact selection, domain validation, ownership, overwrite eligibility, transactions and rollback, and CLI or MCP error reporting. FileHelper MUST own filesystem mechanics and path/link enforcement only.
- **FR-008**: The migration MUST account for every existing command and its delegated file access, including paths that do not need a project. Policy preflight and a changed-code guard alone MUST NOT count as completed migration. New and changed code MUST NOT introduce bypasses while legacy access is being migrated.
- **FR-009 — Migration guard**: Automated validation MUST reject newly added or changed direct filesystem calls in Specify source where the migration guard covers them, except at its defined low-level boundaries. It MUST identify the offending location; unchanged legacy calls do not fail this changed-code check and remain migration work.

### Key Entities *(include if feature involves data)*

- **FileHelper**: Specify's scoped owner for symlink-aware file and directory operations.
- **Access boundary**: A trusted directory root and its operation-specific link policy.
- **Project file policy**: The persisted boolean governing supported contained links, with deny as the default and stricter handling for designated metadata.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: Every registered Specify command is accounted for, including nested commands. Each is verified either to perform no Specify-owned filesystem access or to have no direct or delegated access that bypasses FileHelper.
- **SC-002**: The policy fixture matrix covers missing, deny, allow, and invalid policy, including a policy edit between invocations. All cases yield the expected command result, and no rejected fixture changes files outside the selected boundary.
- **SC-003**: The file operation fixtures verify that exclusive operations preserve existing destinations, allowed reads and writes respect contained links, denied deletion leaves the selected tree untouched, and allowed deletion does not descend into link targets.
- **SC-004**: Representative CLI and MCP operations surface helper failures in their existing error formats without reporting success, and projectless operations do not begin requiring a Spec Kit project.
- **SC-005**: A newly added covered bypass is reported and fails the guard; a fixture containing only an unchanged legacy bypass does not fail the changed-code check.

## Assumptions

- This specifies the FileHelper contract and the target state for command adoption, not completion of the migration. Existing direct accesses still need to be inventoried and migrated; this specification does not change executable behavior.
- The scope is filesystem access owned by Specify commands and their shared operations. It does not govern files opened independently by external tools, agent code, or separately invoked scripts.
- See [Scoped FileHelper and project policy](../../design/file-helper.md) for platform-specific behavior, primitive semantics, and the existing migration guard.
- [Project and Feature Selection](../044-project-feature-selection/spec.md) owns root and feature resolution before operation-specific access policy is applied.
