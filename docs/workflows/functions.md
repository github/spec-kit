# Workflow functions

Workflow functions are project-installed Python callables exposed as pipe
filters in workflow expressions. They are installed under
`.specify/workflows/functions/<id>/` and consist of a `function.yml` manifest
and an `__init__.py` module.

## Install and manage functions

```bash
specify workflow function add text --dev ./workflow-functions/text
specify workflow function list
specify workflow function list --json
specify workflow function remove text
```

A package can also be installed from an archive URL:

```bash
specify workflow function add text --from https://example.test/text.zip
```

Omit both source flags to use a catalog. `--force` replaces an existing
package with the same package ID; it cannot replace a function export owned by
another package.

Installation follows the same rules as custom step packages: files are validated
and copied through a private staging directory, symlinks and unsupported file
types are rejected, `.git`, `__pycache__` and `.DS_Store` are not copied, and a
package may contain at most 512 entries, 50 MiB and 32 directory levels. A
`--from` install shows an untrusted-source prompt with the URL before any
request, resolves GitHub release asset URLs, and requires the URL, final URL and
`Content-Type` to agree on the archive format.

`remove` deletes the package directory and its registry entry under the same
project lock as installation. A directory with no registry entry is removed with
a warning; if the directory cannot be deleted, the registry entry is restored.

`list` reads the persisted registry only. It does not import package code and
reports each export's generic usage form. A package that was copied into
`.specify/workflows/functions/` by hand is loaded when a workflow runs but is not
listed, because it has no registry entry.

## Function catalogs

Function packages contain executable Python. Inspect the active sources before
installing from an unfamiliar project. A project can supply its own catalog
configuration. Only add sources whose releases you have reviewed.

```bash
specify workflow function catalog list
specify workflow function catalog add https://example.test/functions.json --name team
specify workflow function search text
specify workflow function info text --versions
specify workflow function add text --version 1.0.0
```

Use `catalog remove <index>` with the zero-based index shown by `catalog list`
to remove a project source. Removing a source leaves installed packages intact.
Plain `info text` prefers installed metadata and works offline for registered
packages. `info text --versions` queries the catalog even when `text` is installed.

### Source selection

The first configured level supplies the entire stack, in this order.

1. `SPECKIT_FUNCTION_CATALOG_URL` selects one install-allowed HTTPS source.
2. `.specify/function-catalogs.yml` selects project sources.
3. `~/.specify/function-catalogs.yml` selects user sources.
4. The built-in `workflows/function-catalog.json` allows installation.
   `workflows/function-catalog.community.json` is discovery-only.

`catalog add` creates an install-allowed project entry. For a discovery-only
source, set `install_allowed: false` in the YAML file. This is also the default
when that field is omitted in a hand-written entry. Before saving, `catalog add`
checks the whole project configuration, even when an environment override is
active. If validation fails, the file stays unchanged.

```yaml
catalogs:
  - name: team
    url: https://example.test/functions.json
    priority: 1
    install_allowed: true
```

Lower numeric priorities win. Declaration order breaks ties. Only the winning
entry supplies versions for a package ID. If that entry is discovery-only or
lacks the requested version, installation stops. `--force` cannot override
the source policy. Search and info cache results for one hour and can show
stale results if a source is offline. Malformed catalog responses stop
discovery. Installation always fetches sources over HTTPS in priority order.
If a source cannot be verified before a match is found, installation stops.
Project cache files never authorize installation.

Use YAML booleans for `install_allowed`. Quoted `true`, `yes`, `1`, `false`,
`no` and `0` also work. Numeric values and collections are rejected.
Write each source explicitly. Project and user configuration reject YAML
merge keys (`<<`) before expansion.
Use strings for `url`, `name` and `description`. Quote values such as `'yes'`
or `'123'` that YAML would otherwise interpret as booleans or numbers.

### Archive releases

Each version supplies one HTTPS archive and the SHA-256 of its exact bytes.
Replace the example URLs and digests with those of your published packages.

```json
{
  "schema_version": "1.0",
  "functions": {
    "text": {
      "name": "Text helpers",
      "description": "Trim spaces in workflow inputs",
      "version": "2.0.0",
      "download_url": "https://example.test/text-2.0.0.zip",
      "sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
      "releases": {
        "1.0.0": {
          "download_url": "https://example.test/text-1.0.0.zip",
          "sha256": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
        }
      }
    }
  }
}
```

`add text` selects the top-level release. `--version` selects an exact version
using the same version normalization as step catalogs. Specify checks the
digest before extraction and verifies the package ID and version in
`function.yml` before replacing files. The registry records `source` as
`catalog` along with the catalog name and digest. Bundle installation of
function dependencies is outside this command's scope.

## Manifest

```yaml
id: text
name: Text helpers
version: 1.0.0
description: Small text transformations.
functions:
  - name: trim
    handler: trim
    min_args: 0
    max_args: 0
    description: Remove surrounding whitespace.
```

Package IDs use the same safe path-component validation as custom workflow
steps. Export names are lowercase identifiers (`a-z`, `0-9`, and `_`) and must
be unique in a package. `min_args` and `max_args` are integers with
`0 <= min_args <= max_args <= 16`; they count arguments after the value being
piped. The defaults are zero. A
bare filter is accepted only when `min_args` is zero. Parenthesized calls must
contain at least one argument and must be within the declared bounds.

The handler is called as `handler(value, *args)`. For example:

```python

def trim(value):
    return value.strip()


def surround(value, left, right):
    return f"{left}{value}{right}"
```

```yaml
- id: normalize
  type: shell
  strict: true
  env:
    VALUE: "{{ inputs.value | trim }}"
  run: 'printf "%s\\n" "$VALUE"'
```

## Loading and trust

Installing validates and copies package files but does not import them. Running,
resuming, adding, or updating a workflow loads installed function modules before
workflow validation. Loading executes Python code, so review packages and
install only from sources you trust. Archive downloads use the same HTTPS and
loopback-HTTP restrictions as other executable workflow packages.

Function names share a flat namespace with built-in and other installed
filters. Installation rejects a name that is a built-in filter or is already
provided by another package, whether that package is in the registry or only
present on disk (the error says "found on disk, not in the registry" in that
case). Runtime loading also fails on a collision, naming every colliding
function and both sources, if packages were copied manually or a new Spec Kit
release introduces a conflicting built-in. The collision check happens before
any package code is imported. Built-in filters are never replaced. If the
functions directory itself cannot be read, the command reports the error and
exits with code 1 (a failed payload with `--json`). Packages with an invalid or
unreadable manifest, or whose module fails to import, are skipped, so their
filters may later be reported as unknown.

The filter registry is process-global while a workflow is loaded. A project
reload replaces the previous project's custom filters. Function handlers must
be stateless and thread-safe because fan-out steps can evaluate expressions
concurrently. As with other workflow side effects, an interruption before a
resume checkpoint can cause an operation to run again; resume provides
at-least-once rather than exactly-once execution.

Custom return values use the existing expression and step-output handling; no
additional function-specific type or JSON whitelist is applied. Exceptions
raised by a handler are normalized as `ValueError` messages prefixed with the
function name, while `BaseException` subclasses are not intercepted.
