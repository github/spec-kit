# Extension Architecture

This document defines the implemented architecture of Spec Kit extensions.
Extensions are project-local content packages that contribute commands, skills,
templates, scripts, hooks, runtime events, and configuration without adding
Python code to the extension runtime.

The implementation and executable tests are the source of truth for this
document. The command adapter conventions in
[Specify CLI Command Architecture](cli.md), the multi-adapter boundary in
[Shared Command Application Architecture](shared.md), MCP exposure in
[Specify MCP Command Architecture](mcp.md), and agent output formats in
[Agent Integration Design](integration.md) remain authoritative for those
respective concerns.

## Responsibilities and boundaries

The extension domain under `src/specify_cli/extensions/` owns:

- parsing and validating `extension.yml`;
- compatibility and command-namespace validation;
- project-local installation, enablement, disablement, update, and removal;
- the installed-extension registry and catalog stack;
- registration and cleanup of extension commands and generated skills;
- layered extension configuration;
- declarative hook registration; and
- extension lifecycle CLI commands.

Adjacent domains own behavior that extensions participate in:

- integrations render extension commands or skills into the active agent's
  native layout and refresh those outputs when the active integration changes;
- presets and artifacts resolve extension-provided commands, templates, and
  scripts as layers in the composed artifact stack;
- events validate and project extension-declared runtime events into supported
  agent-native event configuration;
- bundles install and remove extension components by calling the extension
  manager rather than reimplementing extension lifecycle behavior; and
- shared download, archive, authentication, file-change, and path-safety
  helpers provide common infrastructure.

An extension is declarative content. It does not register Python plugins,
replace CLI handlers, or import executable package code. External executable
agent adapters are integrations and follow
[the separate integration trust model](integration.md#external-adapter-package-contract).

## Manifest contract

Every extension root contains `extension.yml` with schema version `1.0`. The
required top-level mappings are:

```yaml
schema_version: "1.0"
extension:
  id: example
  name: Example
  version: "1.0.0"
  description: Example extension
requires:
  speckit_version: ">=1.0"
provides:
  commands:
    - name: speckit.example.run
      file: commands/speckit.example.run.md
```

`extension.id` is a lowercase alphanumeric-and-hyphen slug. The version is
parsed as a PEP 440 version, and `requires.speckit_version` is enforced against
the installed CLI. Optional extension metadata includes authoring,
categorization, effect, repository, license, tags, and support information.
Most optional metadata is descriptive; it does not grant trust or filesystem
access.

An extension must provide at least one command, hook, event, template, or
script. Supported behavioral declarations are:

- `provides.commands`: canonical `speckit.<extension-id>.<command>` names,
  source files, descriptions, optional aliases, and optional `resources`;
- `provides.templates`: named template files;
- `provides.scripts`: named script entries with optional runtime declarations
  from `bash`, `powershell`, and `python`;
- `provides.config`: templates scaffolded into the installed extension
  directory without overwriting existing files;
- `hooks`: one or more command bindings for a Spec Kit workflow event; and
- `events`: validated agent-runtime event bindings handled by the events
  domain.

Manifest paths are relative to the extension root. Absolute paths, traversal,
and unsafe command or alias output names are rejected. Templates and scripts
always have `replace` semantics when they participate in artifact resolution;
extensions cannot author preset composition strategies.

Each command's `resources` is an optional list of non-empty extension-root-relative
file paths or gitignore-style patterns, using the `.extensionignore` dialect.
Backslashes are normalized; absolute paths, `..` segments, negation, and invalid
patterns are rejected. At installation or skill rendering, each explicit file
must exist and each wildcard must match regular files in the installed package;
symlink matches and a destination of `SKILL.md` are rejected. Wildcards skip the root `extension.yml` and the `.specify-dev` development render cache, so the set never depends on render history. Matches are
sorted and deduplicated. A non-empty list enables skill copy mode, preserving
source-relative paths under each rendered skill. Missing or empty lists retain
no-copy rendering. See [Skill resources](../docs/extensions/developing.md#skill-resources)
for authoring guidance and the working-directory caveat. Symlinks are out of scope: the install copy resolves links in the package, so resolution sees their targets as regular files and does not trace where they came from.

Primary command names must use the extension's namespace. Installation rejects
names and aliases that exactly match a name from another installed extension,
and rejects names whose normalized agent output form conflicts with a core
command. Installed-extension comparisons are not normalized, so differently
spelled names can still converge on the same output path for a particular
renderer. A small set of legacy two-segment command names is normalized to the
canonical form with a warning; hook and event command references are rewritten
consistently.

## Project state and filesystem layout

Extension state is project-local:

```text
.specify/
├── extension-catalogs.yml          # optional project catalog stack
├── extensions.yml                  # installed IDs and declarative hook bindings
└── extensions/
    ├── .registry                   # installed lifecycle and output ownership metadata
    ├── .cache/                     # catalog metadata and downloaded archives
    ├── .backup/                    # removed config and update rollback material
    ├── .rescue-staging-<hash>/     # temporary durable kept-config rescue
    └── <extension-id>/
        ├── extension.yml
        ├── commands/
        ├── templates/
        ├── scripts/
        └── *-config.yml
```

The JSON `.registry` is the lifecycle source of truth for installed
extensions. Each valid entry records version, source provenance, manifest
hash, enablement, priority, installation time, registered command outputs,
registered skills, and, where needed, hashes proving ownership of generic
integration artifacts. `skill_resource_hashes` records copied resource SHA-256
hashes in `project` and `home` buckets, keyed by their recorded paths relative
to the project root and `Path.home()` respectively. Missing or empty buckets
mean no recorded resources. Project scope takes precedence if both roots contain
the destination; destinations outside both roots receive no copies and produce
a warning. Home directories can be shared across projects, so project-local
registry hashes are not exclusive cross-project authority. Lower numeric
priority has higher precedence; ties are ordered by extension ID.

`.specify/extensions.yml` is a separate YAML projection used by declarative
hooks. It contains a normalized installed list, hook bindings, and settings.
It does not replace `.registry`.

Catalog configuration resolves in this order:

1. `SPECKIT_CATALOG_URL`, which replaces the whole stack;
2. `.specify/extension-catalogs.yml`;
3. `~/.specify/extension-catalogs.yml`; then
4. the built-in installable catalog followed by the discovery-only community
   catalog.

Extension configuration merges, from lowest to highest precedence:

1. the top-level `defaults` and `config.defaults` in `extension.yml`, merged
   with `config.defaults` winning on conflicting keys;
2. `.specify/extensions/<id>/<id>-config.yml`;
3. `.specify/extensions/<id>/local-config.yml`; and
4. `SPECKIT_<NORMALIZED_EXTENSION_ID>_*` environment variables.

Configuration files are treated as data. Invalid or unreadable YAML degrades
to an empty layer. Environment variables are nested by underscore-separated
keys, and longer installed extension IDs win ambiguous prefix matches.

Removal and force-reinstallation preserve only top-level files named
`*-config.yml` or `*-config.local.yml`. The runtime `local-config.yml`
override matches the first suffix and is covered by that preservation
convention.

## Lifecycle and data flow

### Discovery

`specify extension search` and `info` merge active catalogs in ascending
priority order. The first catalog defining an extension ID wins. Fetch
failures are isolated per catalog; the operation fails only when no active
catalog can be fetched. Catalog caches are project-local and expire after one
hour; malformed or unreadable cache entries are ignored and refetched.

The built-in community catalog is discovery-only. Its entries may be listed
and inspected but cannot be installed until the user chooses a direct URL or
places the extension in an install-enabled catalog they control.

### Installation

Installation accepts:

- a bundled extension shipped with the current Spec Kit distribution;
- a local directory, including development mode;
- an install-enabled catalog entry; or
- an explicitly trusted HTTPS archive URL.

All routes converge on `ExtensionManager.install_from_directory()` after safe
archive extraction when applicable. The manager:

1. validates the manifest, compatibility, priority, command namespace, and
   install conflicts;
2. when the generic integration is active, validates its registration
   settings, command sources, and unsafe existing output collisions;
3. loads `.extensionignore` and validates declared skill resources, then
   preserves eligible configuration before any destructive force reinstall;
4. copies the extension under `.specify/extensions/<id>/`, honoring
   `.extensionignore`;
5. renders commands or skills for the active integration;
6. registers hooks and the installed projection in `extensions.yml`;
7. commits lifecycle and ownership metadata to `.registry`;
8. restores executable bits for project scripts.

Configuration scaffolding is a caller-owned follow-up rather than a shared
manager step. `extension add`, `extension enable`, and bundle installation call
`scaffold_config()` without overwriting existing targets. Extension
installation during `init` and extension update paths do not scaffold declared
configuration templates.

Development installs may use symlinks to rendered caches where the selected
integration and platform support them. Integrations that prohibit such
symlinks receive ordinary files instead.

### Enablement and integration changes

Disabled extensions remain installed and are excluded from registry-driven
artifact resolution, hook and event projection, and future integration
registration. Enable and disable update registry state and hook bindings. For
the generic integration, disablement also removes owned invocation artifacts
after proving ownership. Other integrations retain already-generated command
and skill files until an integration switch, uninstall, or other reconciliation
removes them, so those stale files may remain invocable while the extension is
disabled.

An extension install targets the active integration recorded in project state.
Projects predating that state may fall back to detected agent directories;
present but invalid active-integration state fails closed and registers no
agent outputs. Selecting, switching, upgrading, or removing integrations
reconciles enabled extension outputs for the affected active agent through the
integration lifecycle. Those post-commit reconciliation steps are
best-effort and surface warnings rather than rolling back a successful
integration operation. `integration refresh <key>` runs the same registration
for any installed integration without selecting it, keeps completed outputs,
and exits with status 1 if any output was skipped or failed.

### Update

Update discovery compares the installed registry version with the winning
install-enabled catalog release and any required bundled copy. It does not
filter candidates for Spec Kit compatibility, so an incompatible release may
still be offered. Exact catalog releases remain bound to the winning catalog
source.

After selection and before mutation, the update command preflights the
replacement archive, including manifest and Spec Kit compatibility checks, and
backs up the extension directory, registry entry, eligible configuration, hook
projection, command files, skills, and symlinks. A failed destructive update
attempts to restore the prior package and all tracked outputs. Backup
directories are unique per attempt; cleanup failures leave an isolated backup
and produce a warning rather than contradicting a committed or restored state.

Update orchestration currently lives in CLI-private
`_command_update_*` modules. It is not a shared typed operation.

### Removal

Removal unregisters tracked command and skill outputs, removes hook bindings,
and deletes the registry entry. By default it copies eligible top-level config
files to `.specify/extensions/.backup/<id>/` before deleting the package.
`--keep-config` leaves those eligible files in the extension directory and
writes a provenance marker so a later install can distinguish intentional
preservation from a partial failed installation.

## Command, skill, hook, and event delivery

Extension command source is agent-neutral Markdown. The active integration's
registrar converts it to the agent's command, recipe, TOML, YAML, or
`SKILL.md` layout, rewrites extension-relative asset paths to the installed
extension directory by default, resolves command references, and records the
generated outputs in `.registry`. Copy-mode skill rendering skips path
rewriting in the body and frontmatter scripts, while still resolving
placeholders; non-skill outputs retain their existing rendering and do not
receive resource copies. The output formats and integration ownership rules are
defined in [Agent Integration Design](integration.md).

Native registration follows the selected integration's output flavor. It
renders primary names and aliases, so integrations whose native command format
is `SKILL.md` create separate primary and alias skill directories. Non-generic
native registration writes its selected destination and may replace an
existing file; the generic integration applies its ownership checks first.
An explicit refresh never replaces a file that it cannot prove was generated;
see [Registered-output record](#registered-output-record).

Command-backed integrations configured to use skills take a separate
supplemental path. That path renders only primary commands as
`speckit-<extension>-<command>/SKILL.md`. A normal install skips an existing
unverified skill file or directory, while an expected development symlink may
be replaced, as may any skill when an integration switch or upgrade forces
registration. An explicit refresh replaces only proven output, and leaves a
skill that a preset currently supplies to the preset phase.

If writing a command or skill fails, its previous content or link (including the
cached content behind a development link) is restored,
or the partial file and the directories created for it are removed. Outputs
completed earlier stay registered, so a retry can continue from them. Files that
the failed operation had not changed are left alone, and so is a file that holds
something other than the start of what the operation was writing.

### Registered-output record

Integration manifests do not list extension and preset outputs. While
registration runs, every agent file it writes is recorded with the SHA-256 of
the written bytes in `.specify/integrations/registered-outputs.json`:

```json
{"version": 1, "outputs": {".claude/skills/speckit-demo/SKILL.md": "<sha256>"}}
```

Keys are project-relative, or start with `~/` for home-scoped integrations.
Spec Kit's own files below `.specify/` are not outputs, but the caches that
development links point to (`.specify-dev/`) are recorded too, because several
agents can link to the same one. The record covers
commands, skills, aliases, Copilot prompts, resource copies, and development
links, whether an extension, a preset, or a project override supplied them.
The core skills that Hermes installs in the home directory are recorded as well,
because the integration manifest lists project files only.
Removing an extension, preset, or integration also removes the entries of the
files it deletes. Entries for files that no longer exist are dropped on the next
save, except for a deleted `SKILL.md` whose directory remains: the entry lets
refresh recreate it there. Each save merges only its own changes under an
inter-process lock, so concurrent registrations by one user keep each other's
entries. If two of them changed the same file, an entry that matches the file on
disk is not replaced by one that does not. The lock file is in a private
per-user temporary directory, not in the project. A rolled-back
`extension update` restores the record along with the files.

`integration refresh` replaces or removes an existing regular file only if one
of these proves that it is generated:

1. its hash matches the record;
2. the target integration's manifest tracks it with a matching hash that was
   not merely recovered;
3. its hash matches `generic_artifact_hashes` or `skill_resource_hashes` in the
   extension registry; or
4. it already equals the new output, ignoring line-ending differences.

Refresh replaces a development link with a copy. It never writes the cache
behind it, which outputs of other agents may link to.
For a development link, the content behind the link is what must be proven, so
edits made through it are kept as well. The same holds for a permitted link that
is written through, such as a linked Copilot prompt. Replacing any other link
leaves its target alone and needs no proof, except in the home directory, where
refresh keeps links that Spec Kit did not create.

Any other file is preserved, reported once, and makes the refresh exit with
status 1. The extension, preset, and reconciliation phases share this check, so
a file preserved by one phase is not overwritten by a later one. The current
content is checked again before every change, so an edit made after an earlier
phase verified or wrote the file is preserved too. Commands whose files are
preserved stay registered, also when an extension or preset moves between
command and skill layouts, so removing it still finds them. The same check
applies before outdated flat command files are retired. When an extension leaves
the skills layout, refresh removes a skill's `SKILL.md` and unmodified resources
one by one, and the directory only if nothing else is left in it. Outputs written
before the record existed and changed since then cannot be verified and are
preserved; removing such a file lets refresh regenerate it.

A missing or malformed record proves nothing. It is project-controlled data and
grants no authority to remove or execute anything: it only distinguishes edited
files from generated ones. Other commands maintain the record but keep their
existing overwrite rules.

### Skill resource lifecycle

Resources are copied only when the corresponding `SKILL.md` is written. Native
skill registration copies to primary and alias directories; supplemental skills
render primaries only. Extension-backed skill restoration after preset removal
also uses copy-mode rendering and resource ownership.

| Operation | Resource behavior |
| --- | --- |
| Install / render | Write and record hashes for copies; skip unowned existing destinations with a warning unless forced. |
| Refresh / integration switch or upgrade | Overwrite hash-matching copies; preserve modified recorded copies with a warning unless the user supplies `--force`. |
| Extension removal / update / force reinstall | Remove recorded resources even if edited, but only a path below `<skills directory>/<generated skill name>/`, anchored at a skills directory that `skill_roots` authorizes: every configured integration skills directory, plus earlier generic output directories derived from the recorded `SKILL.md` paths. The registry is project-controlled, so a record elsewhere (for example under `.git` or `src`) is never removed, and a skill name only counts when it is a validated `speckit-` path (a nested alias has several segments). Home paths are removed only under the resolved skills directories of integrations that declare `registrar_config.home_scoped` (as their `SKILL.md` cleanup does), so a moved home directory, or a moved native directory that is no longer configured, leaves its resources in place. Unsafe paths are skipped with a warning. Update and reinstall then install the new set. Update rollback snapshots every recorded resource path from both buckets. |
| Per-agent unregister | Restrict recorded-path cleanup to the agent's currently resolved skills directory, except for `generic` skill cleanup, which also removes recorded resources under earlier `--commands-dir` locations derived from recorded `SKILL.md` paths; records outside those directories remain. |

`skill_roots` in `extensions/_skill_resources.py` is the single answer to which
directories may hold an extension's skills; `SKILL.md` removal, resource
retirement and the update backup all use it and its `skill_name_parts`
validation, and it expresses an already-resolved path (the generic output
directory) below the lexical project root so a project reached through a
symlink is judged the same way.

Resource cleanup itself does not remove unrecorded paths. Native and generic
skill cleanup leaves unrelated files in place, but existing non-generic
supplemental cleanup removes the entire skill directory, including unrecorded
files. A forced render can overwrite an unowned destination, except during
generic `extension add --force`, whose custom-directory preflight admits only
unchanged owned invocations and previously recorded resource paths.

Hooks are declarative AI-agent follow-up instructions, not direct subprocess
execution. `HookExecutor` is a helper API that filters enabled bindings,
evaluates the limited `config.*` and `env.*` condition grammar, orders hooks by
priority, and renders the invocation syntax for the active integration.
`execute_hook()` returns execution metadata; the calling AI agent performs the
command.

The shipped core command templates do not call `HookExecutor`. They read
`.specify/extensions.yml` directly, preserve configured YAML order, skip
disabled hooks, and skip every hook with a non-empty condition rather than
evaluating it. For remaining hooks they emit optional or mandatory agent
instructions, and the active AI agent performs any mandatory command.

Runtime `events` are a distinct mechanism. The events domain validates their
shape, merges enabled extension declarations with integration defaults and
project overrides, and writes supported agent-native event configuration.
Event dispatch resolves the declared command template and may execute its
frontmatter script under the project process user's permissions with path
confinement and timeouts.

## Artifact registration and resolution

Extensions contribute to the same artifact inventory and resolver used by
presets and core assets. For commands, templates, and scripts, the resolution
order is:

1. project overrides;
2. installed presets;
3. enabled extensions in registry priority order; then
4. core assets.

A successfully loaded and validated extension manifest declaration is
authoritative. A declared but missing or unsafe file is not silently replaced
by a conventionally named file. For legacy compatibility, an absent,
unreadable, or invalid manifest reopens conventional lookup, as does a valid
manifest that does not declare the requested artifact. Commands and scripts
are searched under `commands/` and `scripts/`; templates are searched under
`templates/` and at the extension root. Consequently, an undeclared root-level
template can precede a core template.

Extension layers always use `replace` semantics. Artifact listing and info
project their manifest provenance, active stack entry, concrete source path,
and hook bindings without changing resolver behavior. A corrupt extension
registry causes artifact resolution to fail closed.

When the registry is healthy, the legacy resolver also admits safe
unregistered extension directories at default priority `10`. This compatibility
path is not equivalent to installation: it has no lifecycle or generated
output ownership metadata.

## Bundled extensions and bundles

First-party bundled extensions live under `extensions/<id>/` in the source
tree and are copied into `specify_cli/core_pack/extensions/<id>/` when the
wheel is built. Source and packaged lookup use the same asset resolver.
`extensions/catalog.json` advertises bundled identity and version; contract
tests require catalog and manifest versions to agree so updates are neither
hidden nor repeatedly offered.

A Spec Kit bundle may reference an extension component. The bundle installer
delegates to `ExtensionManager` for bundled or catalog installation,
configuration scaffolding, refresh, and removal. Bundles do not define a
second extension format or lifecycle.

## Trust and security boundaries

Extension content is trusted project content once installed. Commands run in
the AI agent's context, and runtime event scripts run with the permissions of
the invoking process. Manifest validation and path confinement reduce unsafe
packaging and output writes; they are not a sandbox.

Network and package trust rules are:

- catalog URLs require HTTPS, including for local development; archive URLs
  retain the loopback HTTP exception;
- catalog redirects are validated at every hop;
- configured authentication providers may add credentials for matching hosts,
  and redirect handling does not forward them to untrusted hosts;
- catalog responses and downloads are size-bounded;
- archives reject traversal, links, and unsupported layouts during extraction;
- a catalog `sha256`, when present, must match the downloaded archive;
- direct URL installation is default-deny and requires interactive
  confirmation or the explicit initialization trust flag; and
- catalog `install_allowed` controls whether metadata is an install source,
  but does not certify extension safety.

Guarded archive, package, integration, removal, and refresh paths validate
containment or prove ownership with registry records, generated frontmatter,
hashes, or expected symlink targets before mutating user-adjacent artifacts.
This is not a universal property of registry persistence:
`ExtensionRegistry._save()` does not itself validate containment of the
`.specify/extensions` root. Without an active integration file-change observer,
a symlinked root is followed and `.registry` can be written outside the
project.

## Failure and transactional guarantees

Expected manifest, compatibility, catalog, and lifecycle failures use
`ValidationError`, `CompatibilityError`, or `ExtensionError`; CLI adapters map
them to user-facing messages and non-zero exits.

The implementation provides targeted transactional guarantees rather than one
global filesystem transaction:

- manifest, compatibility, priority, namespace, conflict, generic
  active-output, `.extensionignore` loading, and declared skill-resource
  checks precede destructive force removal;
- kept configuration is durably staged and restored across copy failures and
  interrupted retries;
- generic integration registration rolls back generated outputs, hooks, and
  registry state on commit failure;
- update backs up every tracked lifecycle surface before mutation and restores
  it on failure; and
- corrupted registries fail closed in artifact resolution even though registry
  construction normalizes malformed content so repair-oriented lifecycle
  commands can continue.

Best-effort cleanup may leave backups or caches after a successful commit or
rollback. Such leftovers are not treated as active extension state.

## Supported external surfaces

The supported extension surfaces are:

- `specify extension ...` and `specify extension catalog ...`;
- repeated `specify init --extension ...` inputs;
- extension components in bundle manifests;
- `specify artifact list`, `info`, and `lookup` for composed extension
  contributions;
- installed command or skill outputs consumed through the selected agent
  integration; and
- the declarative `extension.yml` package format.

Extension lifecycle operations do not currently have shared typed application
operations or first-class MCP adapters. The experimental MCP server registers
version and artifact tools; its artifact list and info tools can report
extension contributions, but extension add, update, remove, enablement,
catalog, and configuration lifecycle remain CLI-only. This is the implemented
boundary, independent of the broader adapter rules in
[the MCP design](mcp.md).

The Python classes in `specify_cli.extensions` are internal domain APIs used by
Spec Kit itself. They are not a separately versioned third-party SDK.

## Non-goals

The implemented extension system does not:

- execute arbitrary Python plugins from extension packages;
- sandbox command prompts or event scripts;
- treat catalog inclusion as a security endorsement;
- allow extensions to replace core CLI or MCP registration;
- define preset-style append, prepend, or wrap composition strategies;
- install dependencies or arbitrary tools declared in manifest metadata;
- make every manifest metadata field an enforced runtime contract; or
- guarantee all lifecycle operations are globally atomic across every
  filesystem and agent integration.
