# Agent Integration Design

Integrations adapt the shared Spec Kit processes to an AI coding agent. Their
**availability** (built-in, generic, or catalog-only) is separate from their
**output format** (commands, recipes, skills, or a custom layout). The Python
integration registry owns installation behavior; catalogs provide discovery,
not executable integration implementations. Trusted external adapter packages
are installed separately and loaded into that registry for their project.

## Availability

| Route | What ships | How users get it |
|---|---|---|
| Built-in | A registered class under `src/specify_cli/integrations/` and, for discovery, an entry in `integrations/catalog.json` | `specify init my-project --integration copilot` or, in an initialized project, `specify integration install copilot` |
| Generic | The registered `generic` integration, with a user-supplied `--commands-dir` and optional `--skills` | `specify init my-project --integration generic --integration-options="--commands-dir .agent/commands"` |
| External | A catalog entry pointing to an adapter archive | Register a trusted catalog, review the adapter, then `specify integration install sample-agent` |
| Community discovery | Metadata in the default `integrations/catalog.community.json` | Discover with `specify integration list --catalog` or `search`; review its source before configuring an install-enabled catalog |

The default community catalog is discovery-only. Listing, searching, or
fetching catalog metadata never imports catalog code. An install-enabled
catalog permits download, not execution without consent: installation prompts
before downloading/importing an adapter, or accepts explicit
`--trust-integration` authorization. Users must review external code; a catalog
listing is not a code audit or security endorsement.

## Built-in contract

Each built-in agent has one Python-safe subpackage: `copilot` lives in
`src/specify_cli/integrations/copilot/` and exposes `CopilotIntegration`.
Hyphenated keys use underscores in package names. Its class declares:

- `key`: unique user-facing identifier. CLI-backed integrations normally use
  the executable name: tool checks use the key and runtime dispatch defaults
  to it. Agents with a different executable must handle both paths explicitly;
  IDE-only agents use their canonical identifier.
- `config`: agent name, folder, commands subdirectory, install URL, and
  `requires_cli`.
- `registrar_config`: output directory, format, argument placeholder, and
  file extension.

Import and `_register()` the class in `src/specify_cli/integrations/__init__.py`
(both lists alphabetically). This registry is the source of built-in Python
integration behavior. If the agent supports non-interactive workflows, implement
`build_exec_args()` with the full base signature. The `reasoning_effort` and
`context_size` keywords are required only for the settings it translates; accept
an untranslated one only to reject it through `check_dispatch_settings()` (see
[Per-step dispatch settings](#per-step-dispatch-settings)). `options()`
declares install-time `--integration-options`, not per-workflow runtime options.
Agent-specific native events can be declared on the integration. Set
`multi_install_safe = True` only when the integration emits no files or uses a
static, non-overlapping agent root and command directory; shared dynamic paths
are not safe by default.

### Per-step dispatch settings

Workflow `command` and `prompt` steps can request the settings in
`DISPATCH_SETTINGS` (`reasoning_effort`, then `context_size`) for one CLI
invocation. Values are opaque strings whose meaning belongs to the agent's CLI.
Prompt steps pass requested settings to `build_exec_args()`. Command steps pass
them to `dispatch_command()`, whose base implementation forwards only the
requested keywords to `build_exec_args()`. The *receiving method* is therefore
`build_exec_args()`, or `dispatch_command()` for a command step when the
integration overrides it.

Built-in integrations and external adapters opt in per setting with these
`specify_cli.integrations.base` APIs:

- `supported_dispatch_settings`: a `frozenset` of the settings the integration
  translates. Declare it on the class that implements the receiving method.
  `effective_dispatch_settings()` reads the declaration from that class only:
  a subclass that inherits the method inherits support, but a subclass that
  overrides it must declare support again. A declaration on any other class,
  or one that is not a set or frozenset, declares nothing.
- `reasoning_effort` and `context_size` keywords: the receiving method accepts
  one, defaulting to `None`, for each declared setting. Hosts pass a keyword
  only when a step sets that setting, so calls without settings are unchanged.
  Treat any value other than `None` as requested; hosts never pass `""`.
  Translate the value into CLI arguments placed after those from
  `SPECKIT_INTEGRATION_<KEY>_EXTRA_ARGS`, and do not pass it on:
  `IntegrationBase.build_exec_args()` and the format-base builders translate
  neither setting and raise `DispatchSettingsError` rather than drop a value.
- `validate_dispatch_setting(name, value)`: an optional per-setting hook that
  the gate calls before anything runs. The default accepts every value; raise
  `ValueError` to reject a value the CLI would ignore or misread, and the host
  attributes the failure to that setting. If the receiving method itself must
  reject a setting, raise `DispatchSettingsError` with `setting`; without it,
  the step error lists every requested setting with its source. Keep the value
  out of either error's message: it can come from captured output, which Spec
  Kit does not print to the terminal or write to `log.jsonl`.
- `dispatch_setting_hint(setting)`: optional remediation text, such as another
  step field to use instead, which the host appends to its error for an
  unsupported setting. The default returns `None`.

The host gate, `check_dispatch_settings(integration, settings, *, via)`, cannot
be overridden by integrations. Steps run it before executable detection, with
*via* set to `"dispatch_command"` for command steps and `"build_exec_args"` for
prompt steps; the base `dispatch_command()` runs it with `"build_exec_args"`.
For each requested setting, in `DISPATCH_SETTINGS` order, the gate requires a
string of 1 to 64 letters, digits, `.`, `_`, or `-` that starts with a letter
or digit, support under the ownership rule above, and a receiving method that
accepts the keyword or `**kwargs`. It then calls `validate_dispatch_setting()`.
Each failure raises `DispatchSettingsError`, a `ValueError` whose `setting`
attribute names the setting, so the step can report where its value came from.
An unsupported-setting error lists the integrations that support the setting,
and an error about a malformed value reports only its type and length, never
the value. A translating method can also run the gate itself, with *via*
naming that method, so that direct calls are checked too.

The host cannot observe what the receiving method does with a declared
setting. An integration that declares support and then ignores the value, for
example by absorbing it in `**kwargs`, drops it silently: a declaration is a
promise to translate the setting.

### Workflow dispatch search environment

Command and prompt dispatch capture the caller's working directory at workflow
run or resume. Each dispatch copies the current environment and anchors relative
PATH entries to that location for the integration process and its descendants.
This changes the search locations for **all** programs in that child, including
native hooks, not only Python. PATH order and duplicates are retained; an
absent PATH stays absent and an entirely empty PATH remains empty. Direct
integration dispatch preserves its existing empty-PATH subprocess fallback,
which can search the child working directory. Individual empty segments in a
nonempty PATH refer to the caller's directory. If anchoring would insert a PATH
separator into an entry, dispatch fails rather than search unintended paths.
The shell step does not use this PATH transformation. No process-global
environment or working-directory changes are made.

Base command dispatch, Copilot's override and prompt dispatch use the shared
integration environment. Base and prompt dispatch use the shared executable
lookup: bare command names and relative PATH entries stay caller-anchored, while
explicit relative executable overrides (paths with a directory component that
are neither absolute nor drive- or root-qualified) resolve caller-first and fall
back to the project root when absent from the caller's directory. Copilot
retains its existing executable probe and subprocess launch.
On Windows that launch does not use the child PATH or cwd to locate the CLI,
so its selection can still differ from workflow preflight. An explicit relative
Copilot executable override remains relative to the child working directory on
POSIX. Prompt dispatch also retains its existing fallback when the integration
key is found but the executable in its argv is not.

Custom adapter `dispatch_command()` overrides starting subprocesses must use
`integration_dispatch()` as a context manager around the shared
`integration_environment()` and `dispatch_which()` helpers to obtain the same
child environment and preserve context isolation; overrides not using them and
agents started manually are outside this guarantee. Direct base dispatch captures
its own caller location. Hook files remain portable and contain no machine-specific
interpreter paths. Strict native-hook verification can still reject a hook if
the interpreter selected at installation differs from the one selected at
run time; reinstall or upgrade the integration in that environment.

### Context delivery for command steps

An integration may declare `context_delivery_events` as a set or frozenset of
canonical events. This is a promise that its non-interactive CLI loads the
project hooks, fires the event, passes its environment to the hook, and feeds
the envelope output to the model. Effective support also requires a native
mapping, an envelope other than `suppress`, and a `dispatch_command` accepting
`additional_context` (or `**kwargs`). Declarations inherit normally; an
overriding adapter must honor the promise. Test declaration consistency and
provide live evidence for the agent-side behavior. The integration must also
report its installed canonical handlers through `installed_event_handlers()`,
either using a reader for its event format or overriding the method. Return
one `InstalledEventHandler(name, matches_fresh_session)` for each observable
hook, including duplicates and restricted hooks. For native event filters,
set `matches_fresh_session` to `False` when the filter restricts normal
fresh-session dispatch (for example, a `resume`-only `session_start` matcher);
unfiltered or wildcard handlers (absent, `""`, or `"*"`) qualify. `None` means
the installation cannot be inspected. Preflight rejects duplicate reserved
context handlers before checking that one covers fresh sessions. Resolved
configuration must also contain at most one reserved `session_start` handler,
regardless of matchers. Native preflight only sees hooks within the reader's
inspection scope; other hooks may still execute but cannot be checked for
duplicates. The shared `json-named` reader inspects only its reserved definition;
adapter overrides own their inspection scope. The shared dispatcher must exactly
match the current generated template.

Spec Kit installs the hook, runs the handler and writes the envelope. Agent-side
preconditions such as trust, feature flags and authentication belong in each
integration's guide; Spec Kit does not bypass them. The base dispatch removes
inherited context from the child environment even when unset. Legacy overrides
that do not accept the keyword cannot receive context and must clear inherited
context themselves when unset.

Native `json-named` event configs reserve the `__speckit_event__` definition;
its event arrays contain command handlers directly, while other named
entries remain user-owned. Integrations whose native hooks run from the config
file's directory declare `events_cwd_is_config_dir`; dispatcher and
project-relative interpreter paths are rendered relative to that directory.

Integrations whose native hook artifact does not fit the shared config formats
declare `events_format = "custom"` and own their native event lifecycle through
`preflight_custom_events`, `install_custom_events`, and `remove_custom_events`.
`remove_custom_events` returns `True` when a modified or unowned native event
file is preserved on disk so the shared `.specify/events.py` dispatcher is
released from the manifest without being deleted. Custom-events integrations
that declare `context_delivery_events` must also override
`installed_event_handlers()` to report observable installed handlers.

## Output flavors

Choose the smallest base class that matches the agent's native format. The
format bases render shared `templates/commands/*.md`; `IntegrationBase.setup()`
copies templates raw unless overridden. Paths below are relative to each
agent's configured root.

| Flavor | Base class | Typical output | Arguments |
|---|---|---|---|
| Markdown commands | `MarkdownIntegration` | `commands/speckit.plan.md` | `$ARGUMENTS` |
| TOML commands | `TomlIntegration` | `commands/speckit.plan.toml` | `{{args}}` |
| YAML recipes | `YamlIntegration` | `recipes/speckit.plan.yaml` | `{{args}}` |
| Agent skills | `SkillsIntegration` | `skills/speckit-plan/SKILL.md` | `$ARGUMENTS` |
| Nonstandard or dual-mode | `IntegrationBase` or a targeted override of a format base | Agent-specific files, companions, or settings | Agent-specific |

`registrar_config["args"]` selects the installed argument syntax;
`command_filename()` and `setup()` are override points when the native layout
demands them. Keep mode selection, invocation spelling, and registration in
sync. Agent-specific layouts and options belong in the integration code and
the agent's [integration guide](../docs/integrations/index.md).

Core templates that call scripts declare `sh`, `ps`, and `py` commands in
`scripts:` frontmatter; template processing replaces `{SCRIPT}` with the
selected variant. `py` is opt-in; non-interactive init defaults to `sh` on
POSIX or `ps` on Windows. Maintain equivalent stdout behavior across all three.
All PowerShell scripts in the repository and all PowerShell functionality
generated from repository templates MUST target Windows PowerShell 5.1. All
such code must use only language features, cmdlets, parameters, and runtime
APIs available in Windows PowerShell 5.1. Implementations must also account for
encoding, .NET Framework, and process/runtime differences in Windows
PowerShell 5.1 while preserving the required Bash and Python behavioral parity.
Validation evidence for behavioral PowerShell changes must exercise Windows
PowerShell 5.1 or otherwise demonstrate 5.1 compatibility.
Bundled extension commands do not yet use this core-template script routing.
`__AGENT__` and command references are resolved during rendering, not by
adding per-agent wrapper scripts. For `generic`, extension registration
resolves the persisted `--commands-dir` rather than the static registry
placeholder; `--skills` emits skills into that same directory. Extension
commands with declared resources copy those files alongside their rendered
`SKILL.md` outputs, not into other command formats.

## External adapter package contract

A standalone ZIP, tar.gz, or tgz archive needs only these root files (a single
enclosing archive directory is also accepted):

```text
integration.yml
__init__.py
```

The descriptor is adapter metadata, not an inventory of Spec Kit commands:

```yaml
schema_version: "1.0"
integration:
  id: sample-agent
  name: Sample Agent
  version: "1.0.0"
  description: Adapter for Sample Agent
requires:
  speckit_version: ">=1.1.2.dev0"
```

`integration.author`, `repository`, and `license` are optional metadata.
When present in a descriptor or catalog entry, each must be a non-empty string.
Their types are validated before importing package code and on installed reload.
`requires.tools` is an optional list of mappings with a non-empty `name`,
optional boolean `required` (default `true`), and optional PEP 440 `version`
constraint. Installation and `specify check` probe required descriptor tools on
PATH. If a CLI adapter declares no required tools, `specify check` probes its
runtime executable rather than assuming its catalog ID is an executable.
Tool version detection is adapter-specific, not a generic invocation of arbitrary
`--version` commands. The Spec Kit constraint is parsed and enforced on install
and load, including development versions. Legacy `provides.commands` and
`provides.scripts` remain accepted and validated as optional metadata, but
are neither required nor used to install core commands.

The root module exports exactly one concrete `IntegrationBase` subclass with
`key == integration.id`. It can inherit a host format base and use relative
imports from helper modules in its own package:

```python
from specify_cli.integrations.base import SkillsIntegration


class SampleIntegration(SkillsIntegration):
    key = "sample-agent"
    config = {
        "name": "Sample Agent",
        "folder": ".sample-agent",
        "commands_subdir": "skills",
        "install_url": "https://example.com/sample-agent",
        "requires_cli": False,
    }
    registrar_config = {
        "dir": ".sample-agent/skills",
        "format": "markdown",
        "args": "$ARGUMENTS",
        "extension": "/SKILL.md",
    }
    multi_install_safe = True
```

`config.name` must match the descriptor. An optional class `version` must match
its version. Display names are rendered as literal text in discovery and lifecycle output;
brackets and Rich-like tags are valid name content, not console formatting.
`config` and `registrar_config` must provide the fields above; the registration
directory must match `folder/commands_subdir`. Output paths
must be canonical, project-local, and outside `.git` and `.specify`.
Registration extensions must be plain dotted filename suffixes (such as
`.md`) or, for Markdown skills, `/SKILL.md`; path traversal is not allowed.
The public class attribute `invoke_separator` must be a non-empty string;
`dev_no_symlink` and `multi_install_safe` must be booleans, including when
registrar configuration supplies its own optional values.
An explicit `registrar_config.invoke_separator` takes precedence over the class
default. `dev_no_symlink` is enabled when either the class or registrar
configuration enables it. Healthy registration and persisted recovery metadata
use the same resolved configuration.
An optional `registrar_config.legacy_dir` must be a non-empty canonical
project-relative directory under the same reserved-root and symlink restrictions;
home-relative destinations are not supported for external adapters.
A built-in integration whose skills live in the user's home directory declares
`registrar_config.home_scoped = True` (an optional boolean, default false). It
is the only signal extension lifecycle code uses to treat that integration's
resolved skills directory as a permitted home location, for example when
removing recorded skill resources; the engine does not infer home scope from
path strings. External adapters cannot set it.
An adapter's primary root and optional legacy destination must not overlap,
regardless of whether it supports multi-install. Multi-install-safe adapters
also cannot overlap another integration's agent roots or legacy destinations.
Comparisons use case-folded path components on every platform so
packages remain safe on case-insensitive filesystems. Custom
setup must keep generated agent files under its declared root, track writes
with `IntegrationManifest`, and leave shared infrastructure ownership to the
host. Use the host's format bases rather than copied core templates.

CLI adapters override `build_exec_args(prompt, *, model=None,
output_json=True, integration_args=None, integration_options=None,
project_root=None)` as appropriate. Every explicitly declared host keyword
parameter must have a default; accepting omitted keywords through `**kwargs`
is also supported. Validation checks both prompt-only and complete host calls.
This required signature does not change for
[per-step dispatch settings](#per-step-dispatch-settings), and installation
does not check dispatch-setting declarations. An adapter that does not declare
support never receives `reasoning_effort` or `context_size`: a step that
requests either fails before the adapter's CLI runs. Adapters opt in like
built-in integrations, and the host gate checks the declaration and the
receiving method's signature when a step requests a setting.
An adapter using only the host API and
standard library needs no pip installation or source-registry edit.
Import-side-effect registration is rejected.

Catalog entries require matching identity, name, version, and description,
plus `download_url`. Optional descriptor metadata and `requires`, when present
in the catalog, must match too. `sha256` is an optional 64-character hexadecimal
digest of the archive bytes; publishing a pinned URL and digest is recommended.
Downloads use the host authentication configuration, including authenticated
GitHub release assets. HTTPS is mandatory except for loopback HTTP development
servers. Redirects, archive format declarations, traversal, symlinks, and
bounded download/extraction limits are enforced.

### Storage, loading, and lifecycle

Trusted executable packages live in
`.specify/integrations/packages/<id>/`; their provenance, descriptor metadata,
and per-file hashes live in
`.specify/integrations/packages.json`. They are **not** generated agent files
and do not appear in `<id>.manifest.json`. The managed `.specify/.gitignore`
excludes both executable packages and their registry.
Authoritative execution consent lives in `~/.specify/integration-trust.json`,
never in project metadata. Projects containing that canonical trust path,
including a project rooted at `~/.specify`, cannot install or load adapters.
The trust path and local state are validated before importing a candidate.
Each grant binds the canonical project root,
integration ID, and the complete verified package file-hash mapping. Copying
a project, changing users, changing package bytes, or deleting a grant requires
a new local decision; a legacy project `trusted` field grants no authority.
Consent is checked before every load, including configuration-cache reuse.
The trust reader and writer share a 1 MiB byte limit. An update that would
exceed it fails before replacement, leaving the previous grants and recovery
records readable; existing grants are never evicted implicitly. The writer
persists the exact measured UTF-8 bytes, without platform newline translation.
Only recorded, locally trusted packages are loaded, and hash/descriptor
validation precedes import. Missing, modified,
incompatible, or unimportable implementations produce explicit errors.
Python source is verified again when imported, including relative helper
modules; cached bytecode is never used to execute package code.

Execution entry points load installed adapters before setup, agent configuration,
extension/preset registration, artifact resolution, status, and workflow dispatch. Fresh CLI
processes use the persisted package, not the catalog. Changing projects unloads
external registry entries, synthetic Python packages and their submodules, and
refreshes agent configuration/registrar caches in place. Built-in keys cannot
be replaced by packages.
Registry loading and configuration snapshots are synchronized. Each runtime
dispatch pins a context-local project registry and its verified Python namespaces
until dispatch finishes, including lazy relative imports. Switching another
thread to a different project cannot replace that dispatch's adapter, and
independent agent processes are not serialized by the registry lock.
Command and skill registration also pin the target project's registry for the
entire rendering operation, including implementation hooks and lazy relative
imports. A retained registrar or interleaved registration in another project
cannot substitute another project's adapter while rendering.
Catalog listing, catalog discovery, and `integration info` read metadata without
importing installed adapters. Merely checking that a directory is a Spec Kit
project does not load adapter code; registration managers load it when they
actually need the adapter's rendering configuration.
Workflow metadata inspection (`workflow status` and `workflow info`) also leaves
adapters unloaded, even if an installed package is damaged. Workflow run/resume
load adapters within their error-handling boundary and reload before dispatch.
Extension-native event refresh also loads and pins the project's trusted adapters,
including fresh-process event-only extension add/remove and enable/disable.
Adapter loading failures are reported as event-refresh failures, not skipped.

`init --integration`, `integration install`, and `integration switch` can
resolve an uninstalled adapter from an install-enabled catalog. `use` selects
an already installed adapter. `upgrade` downloads the catalog's current
version and requires a new trust decision; it still refuses modified generated
files unless `--force` is supplied. `uninstall` removes executable code and its
registration while retaining modified generated files unless forced.
Adapter lifecycle mutations are project-locked and journal operation-owned
file changes, including package code, metadata, shared infrastructure, and
generated artifacts. Initial inventories retain only names and filesystem
metadata; they do not copy agent trees, user data, or the installed package
store. Content snapshots are created lazily before the first observed mutation,
with an aggregate limit of 128 MiB of file content and 4,096 entries per
transaction. Exceeding either limit fails before the affected write or removal.
Preset and extension package installation/replacement, configuration rescue
directories, and project extension configuration participate in the journal.
Package replacements keep one bounded directory snapshot rather than duplicate
snapshots for every generated descendant. Replacement observations complete at
the actual copy/config-restore boundary, including failed copies, before command
registration or registry commit. Later observed descendant writes update that
directory's recorded identity without taking duplicate snapshots.
External init aborts its transaction when a requested preset or extension install
raises; built-in init without an external transaction retains its best-effort
optional-install behavior. Late external-init failures therefore
remove new packages and restore pre-existing package contents, not orphan sources
after their registries and agent outputs have been rolled back.
Failed setup or durable package commit restores those
changes, not entire agent directories or all of `.specify`. Independent workflow
progress and unowned user files are left untouched.
A built-in `upgrade`, or a built-in `init` into an existing directory, with no
external transaction journals the same way until its manifest and integration
state are saved, because `setup()` writes generated files, in place where they
exist, before the new manifest does. The upgrade journal starts before the first
shared-infrastructure refresh; the init journal starts at `setup()` and ends at
the `integration.json` write, so init's later shared-infrastructure install and
optional steps run after that commit, as before. Both journals' scopes are
`.specify` and the integration's own output. They take no project lock and read
no other integration's state; when the journal cannot cover the operation (a
symlinked or unsafe scope, an unreadable directory), it runs unjournalled as
before rather than failing. Extension and preset re-registration runs after that
commit, as best effort. A failed `init` into a new directory still removes the
directory instead.
Rollback also removes directories the operation created through
`make_directories()` and that are still empty, such as an output directory
`setup()` created before failing. It never removes a file that way, and it
leaves alone an empty directory that appeared from elsewhere during the
operation. A third-party `setup()` that calls `mkdir()` directly can leave an
empty directory behind after a failure.
While the lifecycle journal is active, install/switch failure handlers defer
cleanup to it rather than forcing teardown or rewriting fallback state first.
This preserves pending-file conflicts and the original directory inventory.
Rollback removes newly created empty parent directories only until the first
pre-existing parent;
original empty directories are preserved in project and built-in home scopes.
This includes empty Kimi legacy directories removed during migration or teardown;
non-empty legacy directories are not snapshotted merely for parent cleanup.
This also applies when an adapter records an already-written file.
Custom writes to existing files must use `IntegrationManifest.record_file()`
or the host's before-write primitives, such as
`IntegrationBase.write_file_and_record()`. `record_existing()` alone remains
supported for new files and unchanged existing files; it cannot recover bytes
already overwritten outside the journal. Such an unobserved overwrite fails
explicitly, retains the resulting file rather than deleting it, and reports
that its original bytes cannot be restored.
Concurrent edits to a managed file are preserved and reported with retained
recovery snapshots; a later host
write refuses to overwrite an edit made after its previous write. Extensions and presets
remain independently installed and follow the active integration as before.
If a write fails before its completion is observed, changed or newly present
bytes cannot be attributed to that operation. Rollback leaves those pending
paths untouched and retains recovery snapshots, including when a previously
existing path was deleted. An unchanged pending path needs no restoration.
Host settings merges, native event updates/removal, legacy migrations, and
extension/preset rendering caches participate in the journal without becoming
uninstall-owned files. Existing built-in home-scoped destinations are journaled
only for participating built-ins; external adapters remain project-local.
Host write helpers reject symlinked destinations and ancestors before creating
directories or writing. Manifest recording validates lexical paths before
resolution, including project-local and dangling symlinks, so resolution cannot
hide a link to an unrelated project file. Removing an owned leaf symlink unlinks
the link itself without following its target; declared output directories cannot
be symlinks. Manifest cleanup validates lexical ancestors before reading or
deleting a tracked file and immediately before unlinking it, even without an
active lifecycle journal. Unsafe paths are reported as preserved files rather
than followed through a symlink. Empty-parent pruning establishes its project
root as a non-link child of a retained parent handle and uses that root's
anchored, directory-only removal; a substituted root is not adopted for pruning.
Its emptiness checks and lifecycle journal observations remain pathname-based,
so this does not protect those observations or rollback against concurrent
namespace changes, nor does it anchor other lifecycle filesystem operations.
Cancelling initialization discards the prepared adapter without installing code
or reporting success. Stable lifecycle locks are user-local and keyed by
canonical project root, so cancellation does not create target lock scaffolding;
rollback removes a newly created target root only when it remains empty.
Local consent is atomic and user-local; a grant for an explicitly authorized
package may remain after failed setup, but cannot authorize different bytes or
a different project.
Metadata changed by another operation during preparation is not overwritten;
the operation exits with an explicit retry error.
External uninstall unregisters the adapter's owned extension/preset artifacts
before unloading its code, preserves user-modified contributions, and
re-registers contributions for a remaining default integration.
If filesystem recovery itself fails, the error reports retained snapshot
paths for manual recovery rather than deleting the only backup.
`upgrade --force` and `uninstall --force` can recover a recorded adapter whose
implementation is missing, modified, incompatible, or fails to import. Recovery
excludes only that adapter, validates the others, and uses validated manifest
ownership and registrar configuration saved in the user-local trust store for
cleanup. Recovery records bind the project and adapter to the previously trusted
package identity, verified registrar configuration, and generated paths.
New records retain the verified package file-hash mapping locally, so recovery
checks the package identity against its original project, key, and hashes,
not damaged bytes or edited project metadata. The identity must still have a
local trust grant; otherwise cleanup treats ownership proof as unavailable and
preserves generated files. Older hash-less ownership records remain supported
when their package identity has a local grant.
Ownership is replaced only after the durable package loads successfully, so a
failed upgrade cannot replace the previous adapter's recovery authority.
Generated-file manifests distinguish `whole`, `partial`, and `shared`
ownership. The event dispatcher is shared; merged native event settings are
partial. Trusted host event refreshes update only their touched ownership
claims in the user-local record, and active lifecycle transactions defer those
updates until their project writes commit. Editable project manifests cannot
add unrelated cleanup authority or promote shared settings to whole-file
ownership. Damaged fallback cleanup preserves shared and partial files,
including with `--force`; manual event cleanup may be needed. Older local
records without ownership modes conservatively preserve unproven files.
Edited project configuration or forged manifest ownership is rejected, as is
cleanup overlapping another integration's root. It reports this
recovery explicitly and never bypasses catalog source policy or the replacement
package's trust decision. Ordinary selection and lifecycle operations still fail
explicitly for damaged installed implementations.
After copying a project or changing users, review the adapter and run
`specify integration upgrade <id> --force --trust-integration` using an
install-enabled catalog to establish local consent. Forced uninstall can remove
an untrusted or missing package without importing it.
Forced recovery also accepts a recorded package leaf replaced by a regular file
or a symlink: it unlinks that owned leaf without following it, while rejecting
symlinked ancestors. Failed commits restore the original damaged leaf.
When local ownership proof is unavailable, including copied projects or older
grant-only trust stores, recovery preserves old generated files from cleanup and
warns that manual cleanup may be needed. A newly trusted replacement still
renders its declared destination under normal `upgrade --force` semantics;
old-only destinations are not deleted using unverified project metadata.

See the [catalog contract](../docs/integrations/catalog.md) and
[user reference](../docs/integrations/cli.md) for public commands.

## Ownership and lifecycle

An installation records its files and SHA-256 hashes in
`.specify/integrations/<key>.manifest.json`. Custom `setup()` code must track
files it creates via the manifest (`record_file()` or the base class's
write-and-record helpers). These APIs accept `ownership="whole"` (the default
for generated files), `"partial"`, or `"shared"` where applicable; recording
an existing file without a new mode retains its current mode. Do not claim
whole-file ownership merely because you merged settings into a user file:
partial and shared files are preserved by manifest-only uninstall.
`teardown()` preserves modified tracked files by default; `--force` can remove
them. Keep agent-specific settings and events consistent with that lifecycle.

`init`, `integration install`, `switch` and `upgrade` call
`preflight_setup(project_root, parsed_options, *, script_type)` before they
write shared templates, scripts or integration files. Override it to reject a
setup that would fail partway, raising `ValueError` or `OSError`; the CLI then
exits with the message and changes nothing. The default accepts every setup. The
lifecycle also runs shared event-destination preflight before writes and passes
the resolved event map to setup, and `switch` and `uninstall` preflight outgoing
event cleanup before teardown mutates or deletes files.

Event cleanup releases only the departing integration's dispatcher claim.
It deletes `.specify/events.py` only when that integration's current or prior
manifest records a produced copy and no other installed integration references
it. Unowned, partial, or merely recovered files are preserved, even with `--force`;
modified managed dispatchers are preserved with a warning unless forced.
An exact match with the current generated dispatcher (LF or CRLF) also permits
last-consumer cleanup when another integration regenerated the file and left
this integration's recorded hash stale. Matching generated content alone never
establishes ownership.
If the prior ownership manifest or non-forced dispatcher content cannot be
read, cleanup warns and preserves the dispatcher without blocking cleanup of
other integration-owned files.
Empty-event upgrades consult the prior manifest so the last managed dispatcher
is still cleaned up. Event helpers accept keyword-only `force=False`.
Teardown forwards `force` to `remove_events()` overrides that accept it
explicitly or via `**kwargs`; legacy `(project_root, manifest)` overrides
remain supported without that keyword. Signature compatibility is checked
before invocation, so errors raised inside an override are not retried.
Custom `setup()` implementations forwarding event emission should pass through
`opts["force"]` when present.

The integration does **not** own agent context files such as `AGENTS.md` or
`CLAUDE.md`. The opt-in `extensions/agent-context/` owns their defaults,
configuration, and managed sections; do not add `context_file` fields or
context-file handling to the CLI. `specify init` does not enable the extension
implicitly. Extensions and presets register command or skill overrides for the
current default integration, not every installed integration.

## Integration delivery boundary

Integration-specific behavior belongs in the integration package. Its delivery
PR may also include registry wiring, catalog metadata, integration-specific
tests, documentation, and agent-specific devcontainer tooling outside that
package. File location alone does not determine whether a separate PR is needed.

Every user-visible, agent-specific integration change MUST update
`docs/integrations/<key>.md` in the same change. Document behavior shared across
integrations in the [shared CLI reference](../docs/integrations/cli.md),
not in individual agent pages.

If delivery requires changes to shared runtime behavior, integration base
classes, rendering, lifecycle management, CLI behavior, or core templates or
scripts, it requires **at least two PRs**: a separate prerequisite PR for the
shared behavior and a PR for the integration itself. The shared change must
have independent justification and behavioral coverage, including regression
evidence for bug fixes, and must work and be testable without the new
integration. An agent-specific workaround is not sufficient justification for
changing core behavior.

The integration PR must identify its prerequisite PRs and must not merge until
they have merged. See the
[integration PR submission requirements](../CONTRIBUTING.md#integration-pull-requests).

## Adding an agent

1. Create the integration subpackage and class using the smallest matching
   format base. Define `config` and `registrar_config` for the agent's actual
   output layout.
2. Register the class alphabetically and add a matching entry to
   `integrations/catalog.json`.
3. Add focused coverage in `tests/integrations/test_integration_<package_dir>.py`
   for metadata, generated output, installation, and uninstall (including
   preservation of edited files where applicable).
4. Exercise `specify init my-project --integration <key>` and the install/uninstall
   lifecycle; update the [supported agents](../docs/integrations/index.md)
   and devcontainer setup if the agent needs additional tooling.

Prefer existing bases and shared processing over copied setup loops.
