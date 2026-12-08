# Feature Specification: Agent Native Event Runtime

**Feature Branch**: `feature-021-event-runtime`

**Created**: 2026-12-08

**Status**: Draft

**Input**: User description: "Add a standalone specification for agent-native events."

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Subscribe to an agent lifecycle event (Priority: P1)

A project member configures a handler that runs when their coding agent reaches a supported lifecycle event.

**Why this priority**: Native events respond to the agent lifecycle without requiring the user or model to invoke a Spec Kit command.

**Independent Test**: Combine one integration default and two extension handlers on a supported event, then refresh a second integration that does not support that event.

**Acceptance Scenarios**:

1. **Given** a supported event with a default handler and two eligible extension declarations, **When** events are refreshed, **Then** all three are configured under the corresponding native event, with defaults first and extension contributions in extension ID order.
2. **Given** a recognized canonical event that an integration does not support, **When** events are refreshed, **Then** no native subscription is created for it and the omission is reported.
3. **Given** a subscribed event with a matcher, **When** a native agent that supports that matcher evaluates the event, **Then** the agent applies its native matching rules. Spec Kit does not promise identical matching across integrations.

### User Story 2 - Run a script and return agent-compatible output (Priority: P2)

A project member uses a handler to react to event data and, where supported, add context to the agent.

**Why this priority**: An event can provide context or perform a local action without sending the handler's command instructions to the model.

**Independent Test**: Dispatch an inert script from a native subscription with a non-ASCII payload, then compare context-capable and output-suppressed events and repeat with an unavailable script.

**Acceptance Scenarios**:

1. **Given** a native subscription whose command resolves to a runnable project-contained script, **When** the agent delivers the event, **Then** the script runs in the project with the event payload and its declared arguments, without sending the command body to the model.
2. **Given** nonempty handler output, **When** the subscription runs, **Then** the output is passed through, wrapped for native context injection, or suppressed according to the integration and event. For example, Copilot supports context from `session_start` and suppresses handler stdout for `user_prompt_submit`.
3. **Given** a missing handler, a nonzero script exit, or a script that exceeds its budget, **When** the subscription fires, **Then** the dispatcher distinguishes a warned no-op from a handler failure or timeout. The agent controls what that failure means for its own session.
4. **Given** a project using the generated dispatcher without a compatible installed Specify CLI, **When** an ordinary convention-named script is dispatched, **Then** the local fallback can run it while still rejecting script paths outside the project.

### User Story 3 - Override or retire a subscription without disturbing user hooks (Priority: P3)

A project member changes the event set without losing unrelated native hooks or affecting other agents' subscriptions.

**Why this priority**: An extension update or an explicit opt-out must not silently reactivate retired behavior or remove the user's own configuration.

**Independent Test**: Configure two installed event-capable integrations with separate user hooks. Apply a valid replacement, a malformed replacement, and an explicit disable, then change an extension's enablement.

**Acceptance Scenarios**:

1. **Given** integration defaults and eligible extension handlers, **When** the project supplies a valid override for one integration, **Then** it replaces that integration's entire event map. An explicit empty map removes its managed subscriptions; an invalid override warns and keeps the accumulated defaults and contributions.
2. **Given** an integration whose event delivery is explicitly disabled, **When** an extension is installed, removed, enabled, or disabled, **Then** the integration stays opted out. Other installed event-capable integrations refresh independently of which agent is active.
3. **Given** managed and user-authored hooks in a supported native configuration, **When** managed subscriptions are refreshed or removed, **Then** unrelated user hooks are retained. A shared dispatcher remains available while another installed integration still references it.

### Edge Cases

- Canonical events are `session_start`, `pre_tool_use`, `post_tool_use`, `user_prompt_submit`, `stop`, and `session_end`. Each integration decides which it can deliver, and how they map to the native lifecycle.
- A missing script can leave a configured native subscription that does nothing when fired. A stale subscription does not make an explicitly disabled extension an eligible script source.
- Relative script references can point to another location inside the project, but absolute references and references resolving outside it are not executable through the dispatcher. The fallback does not promise the full resolver's manifest-aware lookup.
- Empty handler output supplies no context. The generated native invocation defaults to a 60-second handler budget unless overridden; the manual runner has its own default.
- Unreadable or unsupported native configuration is not overwritten just to install managed entries. Reported refresh failures are collected without skipping the remaining integrations.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: Resolve the event set per integration: append eligible extension declarations to integration defaults, replace the whole set only with a valid project override, and give an explicit event-delivery opt-out precedence over all sources.
- **FR-002**: Subscribe each eligible handler separately under the integration's supported native event. Carry the handler's timeout and any supported native matcher without presenting matchers or supported events as uniform across agents.
- **FR-003**: Execute the named handler's eligible script, not the command text, in the project context. Forward valid UTF-8 input, reject a piped payload above 1 MiB before script execution, enforce the handler timeout, and use only project-contained script references on the full and fallback runtime paths.
- **FR-004**: Emit handler output in the native form selected for that integration and event, including suppression where required. Distinguish no runnable script from a nonzero handler exit, timeout, or launch failure without promising how an agent treats a failed hook.
- **FR-005**: Refresh native subscriptions for installed event-capable integrations after extension lifecycle changes, honoring each integration's stored opt-out. Replace or remove Spec Kit-owned entries without deleting unrelated user hooks or a dispatcher still referenced by another integration.

### Key Entities

- **Canonical event**: A lifecycle name independent of any agent's native event name.
- **Native subscription**: One integration's delivery of a configured handler for a supported event.
- **Handler**: The named command's runnable script, arguments, and time budget.
- **Event map**: A per-integration set of resolved subscriptions.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: The three-handler fixture retains three subscriptions in order on the supported integration and zero for that event on the unsupported integration.
- **SC-002**: Context-capable and output-suppressed fixtures produce their expected outputs with zero command bodies sent to the model; a missing or out-of-project script and an oversized payload each execute zero scripts.
- **SC-003**: The valid override, malformed override, and explicit opt-out each produce the expected subscription set; refresh changes zero unrelated user hooks and does not remove a dispatcher still in use.

## Assumptions

- This documents native event delivery, not extension phase hooks or the public direct-invocation contract. See the [extension runtime spec](../016-extension-runtime/spec.md), [event CLI spec](../004-specify-event/spec.md), and [integration event reference](../../docs/integrations/cli.md#runtime-events).
- Native event payloads, matcher semantics, context support, and the impact of handler failure on the session belong to the coding agent. Users review script sources before enabling them.
