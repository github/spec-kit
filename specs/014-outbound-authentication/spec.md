# Feature Specification: Specify Outbound Authentication

**Feature Branch**: `feature-014-outbound-authentication`

**Created**: 2026-12-08

**Status**: Draft

**Input**: User description: "Create the specification for the authentication mechanism in the codebase and their key requirements"

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Access private sources with an explicit credential (Priority: P1)

A contributor or automation operator can access private catalogs, component archives, and release information without exposing a credential to unrelated hosts.

**Why this priority**: Public sources must continue to work without setup, while private sources need a predictable way to opt in.

**Independent Test**: Use a temporary user configuration, dummy tokens, and controlled destinations. Compare requests to an exact host, an allowed subdomain, the wildcard's bare domain, and an unrelated host.

**Acceptance Scenarios**:

1. **Given** no user authentication configuration, **When** a supported command contacts a public source, **Then** it sends no authentication even if a token environment variable is set.
2. **Given** a valid entry in `~/.specify/auth.json`, **When** a request matches an exact hostname or a configured subdomain wildcard, **Then** the selected provider may attach the configured credential. A wildcard does not match its bare domain or a lookalike hostname.
3. **Given** several matching entries, **When** an entry has no usable credential or the server rejects its credential with `401` or `403`, **Then** the next matching entry is considered in file order. If none works, the request is attempted without credentials, unless acquisition itself failed in `github-cli` mode. Other HTTP errors, transport rejections, and network failures do not trigger credential fallback.

---

### User Story 2 - Obtain credentials without changing sign-in state (Priority: P1)

An operator can choose a configured token, reuse an existing provider CLI login, or use service credentials where supported.

**Why this priority**: Operators need to know what must be configured and whether an unavailable credential stops the request.

**Independent Test**: Exercise each provider and scheme using dummy credentials and controlled CLI and token-service responses. Check missing credentials, repeated GitHub CLI lookups, and failure output.

**Acceptance Scenarios**:

1. **Given** a configured static credential, **When** an entry is used, **Then** Specify uses the inline token first if present, otherwise the named environment variable. A missing or blank environment value does not produce an authentication header.
2. **Given** a `github-cli` entry, **When** a matching request needs a token, **Then** Specify requests it from the existing GitHub CLI login for the entry's first, exact hostname. It uses that hostname rather than inferring one from the request. Successes and sanitized acquisition failures are reused for that hostname only within the current process. An acquisition failure stops that request before any attempt to the target, without credential or anonymous fallback.
3. **Given** an Azure DevOps entry using an existing Azure CLI login or configured service credentials, **When** supported acquisition fails to produce a usable token, **Then** the entry is skipped. A service-credential request is sent only to the Microsoft token endpoint and does not follow redirects.

---

### User Story 3 - Keep credentials scoped during downloads (Priority: P1)

A contributor can download from an authorized source that redirects to a distribution host without transferring source credentials to that host.

**Why this priority**: A permitted download destination and a permitted credential recipient are not necessarily the same.

**Independent Test**: Use controlled request and redirect fixtures with dummy credentials, including approved and unapproved HTTPS hosts, unsafe destinations, and GitHub release metadata for the wrong repository.

**Acceptance Scenarios**:

1. **Given** a disallowed initial URL, **When** a command tries to fetch it, **Then** Specify rejects it before acquiring a credential or making a request. The shared client requires HTTPS except for loopback HTTP; catalog source rules still require HTTPS.
2. **Given** a valid redirect, **When** the destination is outside the credential entry's hosts, **Then** Specify follows it only if the download policy permits it and sends no source credential. A later hop does not restore a stripped credential. A downgrade or a remote-to-local redirect is rejected rather than followed.
3. **Given** a GitHub release download that requires asset discovery, **When** Specify resolves it using release metadata, **Then** it accepts a matching asset only at the expected provider API origin and numeric asset endpoint for the same owner and repository. A configured GitHub Enterprise Server uses its own API; a data-residency tenant requires both its web and paired API host to be authorized.

### Edge Cases

- A missing user authentication file is normal. If the shared request client cannot read or validate a present configuration, it warns and proceeds without configured credentials. It does not apply a partially valid file. The configuration result is reused for the process; edits take effect in a subsequent process.
- On POSIX, authentication configuration readable by group or others produces a permissions warning, not a request failure.
- GitHub CLI acquisition is bounded to 10 seconds; Azure CLI and Azure service credential acquisition are each bounded to 30 seconds. Specify does not start interactive sign-in, and does not persist an acquired GitHub CLI token.
- An authentication or URL-policy rejection is not a catalog availability failure. In online bundle catalog and reference validation, it must not be hidden by substituting a packaged snapshot or reporting an unchecked reference as an availability warning. Other callers retain their own documented failure and availability behavior.
- Authentication grants access to a resource, not permission to install from a discovery-only source or to bypass archive trust, integrity, or certificate checks.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: Outbound HTTP authentication MUST be opt-in through ordered user-level entries in `~/.specify/auth.json`. An entry MUST identify its destination hosts, provider, and compatible scheme, and supply the fields required by that scheme. Absent or unmatched configuration MUST NOT cause implicit use of ambient credentials.
- **FR-002**: Specify MUST support GitHub `bearer` and `github-cli`; Azure DevOps `basic-pat`, `bearer`, `azure-cli`, and `azure-ad`; and Bitbucket `bearer` and `basic`. Static schemes MUST require an inline token or named token environment variable. Bitbucket Basic MUST also require a nonempty username without a colon. Azure service credentials MUST require tenant and client identifiers and a named client-secret environment variable.
- **FR-003**: Credential selection MUST match hostnames case-insensitively using exact names or a leading `*.` for subdomains only. It MUST preserve configured entry order. The shared request path MUST NOT accept a caller-supplied authorization header as a substitute for configured credential selection.
- **FR-004**: A request receiving `401` or `403` after obtaining a credential MUST try remaining matching entries and, if exhausted, an unauthenticated request. A GitHub CLI acquisition failure MUST stop the request without fallback; Azure acquisition returning no usable token MUST skip that entry. Other request failures MUST NOT be treated as alternate-credential signals.
- **FR-005**: GitHub CLI authentication MUST use the first configured host as the exact credential hostname, reuse outcomes only in memory for that hostname, and report acquisition failure without printing the token or GitHub CLI output. Azure service credential exchange MUST NOT forward its client secret through a redirect.
- **FR-006**: Specify MUST enforce URL policy before credential acquisition and on every redirect, keep HTTPS certificate verification enabled, and retain authorization on a permitted redirect only while the destination remains within the selected entry's hosts and does not downgrade transport. Command-specific URL policies MAY be stricter.
- **FR-007**: GitHub release asset discovery MUST limit accepted metadata URLs to the expected API origin, repository, and numeric release asset endpoint. Enterprise discovery MUST use authorized enterprise hosts, including the trusted web/API pairing for data-residency tenants.
- **FR-008**: Specify MUST distinguish authentication and transport policy failures from ordinary source unavailability where callers rely on that distinction. Credentials MUST NOT appear in credential-acquisition diagnostics, and successful authentication MUST NOT relax source install policy.

### Key Entities *(include if feature involves data)*

- **Authentication entry**: An ordered provider and scheme selection, its authorized host patterns, and its credential source.
- **Credential**: A static token, token from an existing CLI login, or token obtained for configured service credentials.
- **Request destination**: The initial URL or a redirect hop, subject to transport checks and the active entry's credential scope.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: All configured provider and scheme fixtures send the expected credential form to allowed hosts; none of the missing-configuration, unmatched-host, wildcard-apex, or lookalike-host fixtures sends a credential.
- **SC-002**: The fallback fixtures verify the exact request sequence for `401`/`403`, missing credentials, and ordinary request failures. A GitHub CLI acquisition failure produces zero requests to the destination, with no token or helper output in the failure message.
- **SC-003**: The redirect fixtures forward zero credentials to unlisted hosts, and the disallowed-destination and token-exchange redirect fixtures make zero requests to those destinations.
- **SC-004**: Public GitHub, GitHub Enterprise Server, and data-residency fixtures accept their expected release asset endpoints and reject metadata with a mismatched origin, repository, or endpoint.

## Assumptions

- This is a baseline of existing outbound authentication for Specify-managed remote catalogs, packages, and release requests, not a new account system or login command. Git transport, inbound MCP authentication, agent sign-in, and credentials used independently by workflow steps or child tools are out of scope.
- Provider permissions and prior CLI sign-in are the operator's responsibility. Acceptance can use fixtures and dummy credentials without contacting a live service. See the [authentication reference](https://github.github.io/spec-kit/reference/authentication.html) for configuration examples.
