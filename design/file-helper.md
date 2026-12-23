# Scoped FileHelper and project policy

`specify_cli.file_helper.FileHelper` owns filesystem operations under one
explicitly established root. Project-command boundaries now validate persisted
policy, and init-options bootstrap I/O uses the helper. Other existing command
filesystem operations are **not yet migrated**: loading policy alone does not
enforce symlink behavior on those operations. Shared infrastructure uses the
helper for atomic script, template, and managed `.gitignore` content writes;
other shared infrastructure operations, registration, managed storage, catalogs,
scripts and runtime operations retain their existing behavior until their
dependent migration stages.

Only `specify init --allow-symlinks` exposes the setting; init defaults to deny
and persists the literal JSON boolean `allow_symlinks` in
`.specify/init-options.json`. Re-init without the flag records `false`.
Other project-scoped commands validate the selected project's current
configuration each invocation, including successive invocations in one process.
No global flag, per-command override, mutable global policy, or cache is used.
Projectless help/version/tool operations do not require configuration.
`check` is an optional project consumer: it validates any present policy at its
selected cwd/override boundary before loading installed integrations or checking
tools, but still permits a missing project marker or configuration in cwd.
Existing resolution rules, including `SPECIFY_INIT_DIR`, bundle ancestor search,
direct workflow-file roots and explicit init targets, determine which root is
checked; policy loading does not add ancestor discovery.
Event execution retains its cwd-only selection and does not acquire an
override or project-marker requirement; it preflights any present cwd policy
before invoking handlers. Bundle ancestor search continues only when a marker
is genuinely absent. A nearer forbidden/present invalid `.specify` entry fails
at that candidate rather than selecting an ancestor or initializing elsewhere.

Missing configuration or a missing key means deny. Only literal JSON
`true`/`false` values are valid. Invalid JSON, non-object documents, invalid
encoding, unreadable files and invalid values fail explicitly before mutations
at the project boundary. Dangling configuration links are present forbidden
entries, not missing defaults.

Configuration bootstrap reads **and writes** always use a deny-mode helper,
even when stored operational policy or the init flag allows symlinks.
`.specify` and `init-options.json` below the trusted project root must not be
links or unsupported reparse points. Root/OS aliases retain the foundation's
trusted-boundary treatment. For a new init root, `prepare_init_root` creates its
missing suffix using a deny-mode helper rooted at the nearest existing parent;
an existing explicitly supplied root alias is trusted. `preflight_init_root`
validates the original requested spelling without creating a root, including
missing-parent traversal and dangling-parent evidence before canonicalization.
Before presence probes, every prefix preceding `..` must be an existing
directory: Windows can otherwise fold `missing/../existing` into an apparently
existing target. Valid existing-directory/root-alias traversal remains trusted;
prefix permission and other I/O failures remain explicit errors.
Init's external-adapter lifecycle validates existing target policy before
reading integration records, loading adapters or preparing catalog packages.
When that lifecycle requires a
transaction, it creates the target under the existing lock using the original
requested spelling and `prepare_init_root`, before invoking the inner handler.
The recorded pre-transaction directory state retains that spelling, so a newly
created root does not become a spurious existing-directory conflict. Lock,
journal and handler operations retain their canonical project identity after
the original spelling has been validated.

## Policy handoff for dependent migrations

`specify_cli._file_policy.read_project_options(root)` is the strict bootstrap
reader; it is separate from the legacy tolerant `load_init_options` library
API. `project_files(root)` reads policy afresh and returns an immutable
`FileHelper(root, allow_symlinks=...)`. Pass that returned operation owner
explicitly to domain consumers; do not reconstruct a default helper and lose
the policy. `specify_cli._project.resolve_specify_project_files()` performs the
normal existing-project resolution and returns the same handoff for new CLI
adapters. Commands using another established root call `project_files` on
their actually selected root. Retain a helper only for the current operation;
a later invocation resolves a new helper, so manual edits take effect. Use the
returned owner as a context manager, or call `close()` in the owner's cleanup
path, to release retained root handles at that operation boundary.

The `specify_cli.integration_state` helpers are an explicit managed-metadata
exception to this handoff. Their reads and writes of `.specify/integration.json`
always use deny mode, including contained links when `allow_symlinks` is true.
This preserves the
[integration lifecycle's restriction](integration.md#storage-loading-and-lifecycle)
against symlinked write destinations before snapshotting and mutation.
This guarantee does not cover unmigrated consumers such as
`bundles.project.active_integration`, whose containment-checked reads can still
follow contained state-file links.

The shared CLI resolver and bundle ancestor search use a deny-mode FileHelper
probe for the `.specify` marker. Their Path-returning resolvers preflight
policy without changing their return type or domain constructors. They do not
implicitly equip unmigrated domain consumers with an operation helper. Failures
are translated into existing
command diagnostics, with a single `{"error": "..."}` on stderr and empty
stdout for JSON policy failures; artifact/list surfaces preserve their error
envelope contracts. Artifact list/info validate their explicit project roots in
the shared application operations, so CLI and MCP peer adapters share the same
policy semantics while retaining their own error envelopes.

`save_project_options` and the compatibility `save_init_options` writer use
deny-mode bootstrap I/O. Init merges its owned settings into existing valid
options, preserving unrelated fields. Integration option update/clear/version
paths use the strict reader and retain `allow_symlinks`. Unmigrated tolerant
library readers keep their existing missing/malformed fallback contracts.
Configuration writers validate their deny-mode destination before the existing
file-change observer snapshots it, then retain the before/after observer hooks
around the write. Downstream init failures therefore remain covered by the
existing lifecycle rollback, including prior policy and unrelated options.

```python
from specify_cli.file_helper import FileHelper

with FileHelper(project_root) as files:  # deny symlinks by default
    files.mkdir("generated", exist_ok=True)
    files.create_text("generated/config.txt", "initial\n")
    files.write_text("generated/config.txt", "updated\n")
    content = files.read_text("generated/config.txt")
    files.delete("generated", recursive=True)
```

## Boundary and policy

Each helper has a frozen root and `allow_symlinks` setting. Relative operation
paths are root-relative. Absolute paths must be beneath the supplied root or
its canonical equivalent. User operation paths containing `..` are rejected
in their root-relative suffix rather than normalized before inspection. A
caller-established root spelling may itself contain `..`; absolute operation
paths derived from that exact supplied root prefix are supported. Only that
trusted prefix is removed before checking operation components, without
lexically collapsing the root or ignoring traversal in the remaining suffix.
Link targets may contain `..`, but
are walked component by component and may not leave the root, even temporarily.
Windows rooted-but-not-absolute paths (`/outside/file`, `\outside\file`) and
drive-relative paths (`C:outside/file`, `C:`) are rejected for both operation
paths and link targets. They are not root-relative: joining them can reset the
root or drive. Fully absolute paths still require scoped root matching.
For Windows containment comparisons, extended-length drive and UNC spellings
(`\\?\D:\project\file`, `\\?\UNC\server\share\project\file`) are compared with
their ordinary equivalents on both the target and root sides. This does not
resolve links or collapse `..`: accessed hierarchy evidence is retained for
the component walk. The UNC namespace marker is matched case-insensitively,
while the remaining path's original spelling is preserved. External targets,
ambiguous rooted-relative paths, and
unsupported device namespaces are still rejected. POSIX filenames are not
reinterpreted as Windows path spellings.

The caller must establish a trusted, existing directory root. Its alias is
resolved once, including OS and worktree aliases; the root itself and OS
ancestors above it are not subjected to the traversal policy. Thus explicitly
establishing a linked directory as a root trusts that alias even in deny mode.
Links *below* that boundary are checked in both the original accessed path and
any followed target hierarchy. An unrelated project symlink does not prevent
an operation. A helper cannot cross to another root; callers establish separate
helpers for independent project/source/managed boundaries.

On supported deletion backends, construction retains a handle to the canonical
root until `close()` or context-manager exit. Keeping the original directory open
prevents its identity from being reused for a different directory while the
helper is alive; stored device/inode numbers alone are not the binding. On POSIX,
the handle uses search-only access where available. On Windows, construction
requests only root metadata access (`FILE_READ_ATTRIBUTES`) and permits delete
sharing; it does not request directory-list access on the canonical ancestors.
The retained reference selects a tagged identity scheme from that handle.
The full 128-bit `FileIdInfo` identity is preferred. If that query reports
`ERROR_INVALID_FUNCTION`, `ERROR_NOT_SUPPORTED`, or `ERROR_INVALID_PARAMETER`,
or returns an all-zero ID, the helper queries the opened volume's filesystem
and uses `GetFileInformationByHandle`'s volume serial plus nonzero 64-bit file
index only for FAT, FAT32, exFAT, or NTFS. The volume query is handle-relative
and works through the filesystem driver rather than a pathname-based volume
lookup, including when a network driver exposes the necessary information.
ReFS and unrecognized filesystems do not fall back to potentially ambiguous
64-bit indexes. Access-denied, sharing, and other unrelated errors still
propagate rather than selecting a weaker identity.
Before accepting it, construction compares Python-native metadata obtained from
the acquired handle with the initially observed root metadata. This comparison
does not reopen the root pathname, so replacement followed by restoration cannot
substitute a different retained object. The metadata query uses a temporary
non-inheritable duplicate and leaves the original reference open.
If that reference or identity query is unavailable, the native capability error
is deferred to `delete()` rather than preventing ordinary read/write operations.
The cached error remains traceback-free; each failed deletion raises an
independent shallow copy retaining the native error type and filesystem details.

Windows deletion separately pins the canonical ancestry through the drive/share
root without delete sharing, then queries both that root handle and the retained
reference using the already selected scheme. It compares their live identities,
not a cached legacy index: FAT IDs can change after renaming. It neither
renegotiates identity schemes mid-operation nor compares identities from
different schemes. Those operation-time handles require both
`FILE_LIST_DIRECTORY` and `FILE_READ_ATTRIBUTES` on every canonical ancestor,
including those above the helper root, and reject reparse points. An ACL allowing
traversal but not listing can therefore prevent deletion while still allowing
bootstrap reads. Windows deletion also retains non-reparse handles to accessed
parent directories throughout link resolution, before classifying child entries
or reading link targets. Each child is opened relative to its native parent
handle, not by reconstructing an absolute pathname. Metadata and symbolic-link
targets are read from opened leaf handles; directory names are enumerated from
the directory handle. Relative native opens request both
`FILE_SYNCHRONOUS_IO_NONALERT` and `SYNCHRONIZE`, including directories, so
enumeration cannot consume a buffer before a pending directory query completes.
These accessed directories also require
directory-list/read-attribute access. The resolution handles are released after
selection; native mutation parents and root ancestry remain retained during
preflight and removal. Directory sharing locks alone do not prevent in-place
reparse changes: handle-relative operations retain the opened directory object
instead of following its changed pathname. These locks are released at the end of
deletion; the metadata-only reference remains until the helper closes. Automatic
finalization is a compatibility fallback, not a substitute for deterministic
cleanup. Bootstrap configuration and managed integration-state consumers close
their own helpers explicitly. Installed-workflow listing also closes its
`project_files()` owner on every validation, registry-read, and successful exit;
other consumers receiving `project_files()` own its lifetime.
Pinning the root does not make other pathname-based operations
descriptor-relative or change their documented concurrency limitations.

| Operation | Default deny | Explicit allow |
|---|---|---|
| Read file | Reject accessed parent or leaf links | Follow only existing contained regular-file targets |
| Create directory | Reject accessed links before creating parents | Follow contained directory links; reject dangling targets |
| Exclusively create file | Reject accessed links | Follow contained parents; reject an existing leaf without opening its target |
| Atomic write/upsert | Reject accessed links | Replace the resolved regular-file target and preserve every link |
| Non-atomic text overwrite/upsert | Reject accessed links | Update the resolved regular-file target in place and preserve every link |
| Delete leaf link | Reject without mutation | Unlink the link, including dangling, cyclic, or external-target links |
| Delete through linked parent | Reject without mutation | Delete the contained target entry, leaving the parent link intact |
| Recursive delete | Preflight all descendants and reject any link before mutation | Preflight all descendants; unlink links without traversing their targets |
| Create symlink | Reject | Require an existing contained file/directory target |

## API and failures

- `close()` releases the helper's retained root handles and is idempotent.
  `with FileHelper(...) as files:` closes on both success and failure. Operations
  on an explicitly closed helper raise `FileHelperError`.
- `mkdir(path, parents=False, exist_ok=False)` creates directories.
- `directory_exists(path)` checks for a directory under the helper's link
  policy. A missing path returns false; regular and special files raise
  `NotADirectoryError`. Denied links and unsupported reparse points retain
  their policy errors rather than appearing absent.
- `iterdir(path, select=None)` enumerates the selected directory's immediate
  entries in deterministic name order. The optional caller-supplied predicate
  receives each bare name before its entry is inspected. Only included entries
  are validated, and omitting the predicate includes every entry. The directory
  being listed always undergoes the helper's normal path validation. Returned
  paths preserve the supplied absolute directory spelling; relative inputs
  are returned beneath the original spelling of `root`.
- `move_noreplace(source, destination)` atomically moves a staged regular file or
  directory on the same filesystem, without clobbering a destination that
  exists or appears after validation. It uses no-clobber rename on macOS,
  Linux, and Windows; if the primitive is unavailable, the operation fails
  rather than falling back to an overwriting rename. Path validation remains
  pathname-based; atomicity does not extend to parent directory changes.
  Callers own overwrite and rollback policy.
- `temporary_directory(parent, prefix="speckit-")` is an in-root staging
  context manager beneath an existing directory. `prefix` is a name fragment,
  not a path. If both the body and cleanup fail, the body exception propagates
  with cleanup details attached as a note. The yielded path uses the same
  spelling rule as `iterdir`; cleanup uses the resolved staging location.
- `read_bytes(path)` / `read_text(path, encoding="utf-8")` read regular files.
- `stat(path)` returns the metadata of an existing entry after the normal policy
  walk: allowed contained links, including a leaf link, are resolved, and the
  resolved entry itself is not followed. On both POSIX and Windows the entry is
  queried relative to its parent directory once that directory is opened through
  the anchored hierarchy (`dir_fd` on POSIX; native parent-relative handle
  open on Windows without following a leaf link, rejecting non-symlink reparse
  points), so a parent swapped or given an attribute-only reparse update after
  opening cannot redirect the query. The root itself is queried without
  following a link, so a root replaced by a link after construction is not
  followed. Missing entries raise `FileNotFoundError`. It is a
  point-in-time query, not an anchor: callers that act on the result must
  re-check identity on the descriptor they act through.
- `access(path, mode)` answers `os.access` for an existing entry found and
  anchored as `stat` finds it; the policy walk refuses or resolves a leaf link.
  POSIX checks relative to the anchored parent descriptor with a plain
  `faccessat` (no `AT_SYMLINK_NOFOLLOW`, which libc emulates from mode bits
  where `faccessat2` is missing); Windows pins the parent hierarchy first. The
  root is checked against the one established on construction: on POSIX by
  path, after a no-follow `lstat` shows it is still that directory, and on
  Windows through a non-reparse handle whose file ID matches the retained
  root's (that handle allows renaming). A missing root raises and a root
  replaced by a link or another directory is refused. The POSIX root check is
  not atomic, since querying `.` under a descriptor would also need search
  permission: a root swapped for a link after the check can be answered for its
  target. On POSIX it uses the real user and group ids, so it also reports a
  read-only filesystem or a file owned by someone else, which mode bits miss.
  On Windows, `os.access` checks only existence and the read-only attribute,
  not the DACL, so `W_OK` can be granted where the DACL denies writing. It is
  advisory, like `stat`.
- `canonical_root` is the root with OS and link aliases resolved, fixed on
  construction; it is the base that resolved operation paths share.
- `create_bytes(path, content, mode=0o644)` / `create_text(...)` exclusively
  create files with existing parents. A no-follow `lstat` preflight rejects
  existing leaves, including dangling links, before opening the destination.
  This avoids target creation on backends that follow dangling links despite
  exclusive-open flags. `O_EXCL` and `O_NOFOLLOW` (where available) remain in use;
  the policy-resolved parent hierarchy is anchored through creation. POSIX
  opens each resolved directory without following links and creates the leaf
  relative to the final directory descriptor. Search-only handles (`O_PATH`
  or `O_SEARCH`, where available) avoid adding a directory-read permission
  requirement; macOS uses the native `O_SEARCH` value when an older Python
  build does not expose it. Traversal closes each previous parent after opening
  its child, keeping the number of live directory descriptors independent of
  path depth.
  Windows pins the canonical root and every resolved parent with non-reparse
  handles withholding delete sharing. Each anchored directory is opened with
  `FILE_TRAVERSE` and `FILE_READ_ATTRIBUTES` access only: creating an entry
  needs no listing, so an ACL that permits creating files but denies directory
  listing does not block creation.
  Allowed contained parent links and trusted root aliases are resolved before
  anchoring; they are not banned. Parents must already exist, and the supplied
  mode remains filtered by the process umask. Unsupported anchoring primitives
  fail explicitly rather than falling back to unanchored creation.
- `create_private_bytes(path, content)` exclusively creates a file only the
  current user can open, with existing parents, and flushes it before
  returning its metadata, read through the descriptor that wrote it so a caller
  can tell the file from a later replacement. It shares `create_bytes`'s policy walk, no-follow `lstat`
  preflight and anchored parent hierarchy. POSIX creates the leaf with `0o600`
  relative to the anchored parent, and restores owner read and write through
  the descriptor if a restrictive umask withheld them. Before any content is
  written, it refuses (removing the still-empty file) when the file came
  out with group or other mode bits, which means the filesystem ignored the
  mode; when it is owned by a uid other than the caller's effective uid, which
  means the filesystem mapped ownership (some network and container mounts);
  on macOS, with inherited ACL allow entries, which a directory-relative
  create cannot withhold (inherited deny entries are accepted unless they stop
  the owner reading the file); on a Linux NFSv4 mount, when the ACL it reports
  (`system.nfs4_acl`) lets anyone but `OWNER@` read, write or append data or
  change the ACL or owner, or cannot be parsed; or when the owner could not read
  the file back. Linux default ACLs are bounded by the mask the mode sets.
  The owner-only guarantee covers what Linux, macOS and Windows report. ACLs
  on other POSIX systems, and rules a server applies without reporting them (an
  SMB share mounted on POSIX, for example), are outside it: callers must not
  rely on this method alone to keep content private there. It writes and
  `fsync`s through that one descriptor, adding `F_FULLFSYNC` on macOS where the
  filesystem supports it, then flushes the parent best effort through a readable descriptor opened
  from the anchor (search-only and `O_PATH` anchors reject `fsync`); a
  parent that cannot be flushed does not fail the call. Windows creates the leaf
  with `CREATE_NEW`, no sharing, `FILE_FLAG_OPEN_REPARSE_POINT`, and a security
  descriptor naming the current user as owner with a protected DACL granting
  only that user full access, so the content is never readable under an
  inherited ACL. It refuses a stream-qualified leaf (`file:stream`), since a
  named NTFS stream shares its base file's security descriptor, and, before any
  content is written, a volume without `FILE_PERSISTENT_ACLS` (FAT, exFAT),
  which would drop the descriptor. A failure after creation removes the file
  this call created, best effort: POSIX unlinks the name only while it still has the
  created file's identity, checked immediately before the unlink rather than
  atomically with it (an identity never read leaves the name in place), with
  the created inode held open until the check is done so its number cannot be
  reused by a replacement. A name that already holds another file is left, and
  the note names it; a name found empty gets a note that the partial file may
  have been moved rather than a removal failure. A failed close of that held
  descriptor after a complete write raises, leaving the file and saying so in a
  note. A replacement swapped in between the check and the unlink
  is an accepted residual race, since POSIX has no unlink-if-identity primitive.
  Windows marks the open handle for deletion. If that
  removal or the close fails, the original exception is kept and carries a note
  naming the file. A Windows close failure after a complete write leaves the
  file and says so in the note.
- `create_private_directory(path)` exclusively creates a directory only the
  current user can open, with existing parents, through the same policy walk,
  no-follow preflight and anchored parent as `create_private_bytes`. POSIX
  creates it with `0o700` relative to the anchored parent and applies the same
  refusals as `create_private_bytes` (group or other mode bits, another owner,
  inherited macOS allow entries), and also refuses it when the NFSv4 ACL a Linux
  mount reports lets anyone but `OWNER@` list, search or change it, move it
  away, or change its ACL or owner. That ACL is read through a readable
  descriptor opened from the search-only one, or through `/proc/self/fd` when
  the directory withholds read permission. A refusal removes the still-empty
  directory only while it has the created identity. `mkdir` returns no handle on what it made, so a
  directory someone renamed onto the name before the first check would pass
  those checks. POSIX therefore first refuses, with `PermissionError` and
  before creating anything, an anchored parent in which anyone other than the
  caller or root could rename entries: one owned by another user, one writable
  by group or others without the sticky bit, or, on macOS, one whose extended
  ACL has an allow entry granting `delete`, `delete_child`, `writesecurity` or
  `chown`, whomever it names. `writesecurity` and `chown` are counted
  because they let the grantee grant itself the rest. Plain `delete` matters
  on a temp path component (below), which the grantee could move away; on
  the parent alone, refusing it is a deliberate over-refusal. `add_file` and `add_subdirectory` alone are not, since
  adding entries cannot replace one already there, and neither is an
  `only_inherit` entry, which grants nothing on the parent itself (what a new
  directory inherits is checked on it). Only the parent is checked:
  it is reached by descriptor from the established root, so renaming a
  directory above it does not change what the creation, checks and cleanup
  act on. A parent created under umask `002` (mode `0775`) is refused.
  On a Linux NFSv4 mount, a parent whose reported ACL grants anyone but `OWNER@`
  `DELETE`, `WRITE_ACL` or `WRITE_OWNER`, or `DELETE_CHILD` without the sticky
  bit, is refused too, as is such a temp path component (below). ACLs on other
  systems are not inspected, so there only the owner and mode rule out a rename. Windows creates it with a security descriptor
  naming the current user as owner and a protected DACL whose single entry
  grants that user full access and is inherited by every file and directory
  later created inside, so entries need no special creation call to stay
  private. It refuses a stream-qualified leaf and, removing the empty
  directory, a volume without `FILE_PERSISTENT_ACLS`.
- `private_mkdtemp(prefix=...)` is a module function, not a method: like
  `tempfile.mkdtemp`, it creates a new directory under
  `tempfile.gettempdir()`, but through `create_private_directory`, so it is
  owner-only on every supported Python. `tempfile.mkdtemp` leaves a Windows
  directory with the temp directory's inherited DACL on older patch releases,
  and on newer ones also grants SYSTEM and Administrators. The prefix must be a
  name prefix. On POSIX the temp directory is resolved first and the resolved
  path is used, and it raises `PermissionError` when that directory or any
  directory above it fails the parent check `create_private_directory` makes
  (another owner other than root, group or other write without the sticky bit,
  or a macOS or Linux NFSv4 ACL allow entry granting a replacement right), or,
  on macOS, when the temp directory's own extended ACL has any allow entry (deliberately
  conservative: an inheritable one would reach the new directory): in any of
  the others, someone else could rename a directory onto a path the caller
  later uses.
  Each directory is opened search-only, so one with mode `0300` is accepted,
  and its owner, mode and ACL are all read through that descriptor. Where
  Python offers neither `O_PATH` nor `O_SEARCH` (outside macOS), an ancestor
  that cannot be opened for reading, such as a root-owned `0711` `/home` on a BSD whose Python has neither flag, has
  its owner and mode read by path instead. Deny
  entries, such as the `everyone deny delete` macOS puts on home directories,
  grant nothing and are accepted. On Windows
  one `NtCreateFile` call, relative to a handle on the temp directory, creates
  the directory and returns its handle, so nothing can be swapped in before it
  is checked. It must come out owned by the current user with a protected DACL
  that allows no one else and whose owner entry is inherited by files and
  directories at every depth; otherwise it is removed through that handle and
  `PermissionError` raised.
- `pinned_private_mkdtemp(prefix=...)` makes the same directory and returns a
  `PinnedDirectory` with its `path`. On Windows, once the checks pass, the
  creating handle is closed and the directory reopened by name with traverse,
  read-attributes and `READ_CONTROL` rights, without delete sharing; that
  handle is kept only if its file identity matches the one created. A second
  handle reopened from the creating one, with read-attributes access only and
  full sharing, stays open until the reopen by name is done, so the identity
  cannot be freed and reused by a replacement in between. The pin stops
  anyone renaming or removing the directory while paths inside it are used,
  and holding no `DELETE` itself, it does not conflict with `FileHelper`'s own
  opens. If reading the identity or reopening fails, the new directory is
  removed if it is still the one created, and the error notes any directory
  left. On POSIX the checks above already rule out renames by other users; a
  descriptor on the new directory is held until release, so even after the
  directory is removed its inode cannot be reused by one made at the name.
  `release()` lets the directory go, leaving it on disk. `remove()` removes
  the directory, which must be empty: on Windows it releases the pin, reopens
  the name with `DELETE` and removes it only if the identity still matches; on
  POSIX it removes it by path only while the name still has the device and
  inode of the directory created. `remove_tree()` first empties the directory,
  making read-only entries writable without following links, then calls
  `remove()`; on POSIX each of its walks starts only if the name still leads to
  the directory created. On Windows it refuses once the pin has been released,
  since the name may then lead to another directory.
- `write_bytes(path, content, mode=0o644)` / `write_text(...)` atomically
  create or update files with existing parents. Text variants also accept
  `encoding="utf-8"`. A short, exclusively created sibling stages the write.
  If the staging path exceeds a path limit, POSIX retries with a random sibling
  opened relative to the parent directory where supported. Windows retries
  with an extended path only if it identifies the validated parent. Both keep
  the stage directly in the destination directory for normal inheritance and
  do not require subdirectory creation.
  On POSIX, the initial mode is restricted to the requested owner read/write
  bits and filtered by the process umask. After writing, the supplied mode is
  applied with `chmod` using the platform's supported semantics. Metadata and
  hard-link identity are not preserved. Atomic means same-filesystem
  replacement with `os.replace`, not crash durability or protection from
  concurrent path changes.
- `overwrite_text(path, content, encoding="utf-8")` is a **non-atomic** text
  upsert with existing parents, used for configuration compatibility. It uses
  the same accessed-path/link/containment checks as other operations, follows
  only allowed existing contained file targets, and preserves link chains and
  the target inode (including hard-link identity and permissions). New files
  use `0o666` filtered by the process umask; text encoding and native newline
  translation match the previous configuration writer. An encoding or I/O
  failure propagates, and a write failure can leave truncated/partial content.
  This is not hard-link confinement: a hard-linked alias can observe updates.
  After policy resolution, POSIX opens each resolved directory relative to an
  already-open parent descriptor with no-follow flags, using search/path-only
  access where supported so unreadable but searchable parents remain usable,
  and closes the previous directory after opening its child. Descriptor usage
  stays bounded independently of path depth. It then opens the leaf without
  truncation. Windows pins the canonical root and every resolved parent with
  non-reparse handles withholding delete sharing. Each anchored directory must
  permit `FILE_LIST_DIRECTORY` and `FILE_READ_ATTRIBUTES` access. An ACL that
  permits file writing but denies directory listing can therefore cause an
  overwrite to fail before opening the leaf. Existing non-reparse leaves are
  opened without truncation. For a missing leaf, an empty, randomly named
  CRT-created probe in an independently owned runtime temporary directory
  captures the masked creation attributes without changing the process mask. This scratch root is
  pinned separately, contains no project data, and is removed before native
  no-follow exclusive creation of the destination. No disposable sibling is
  created in the project, so destination creation does not require project
  deletion rights. Runtime temporary-storage failures remain explicit errors.
  A leaf introduced between these calls causes an explicit creation error.
  The opened leaf remains held through text I/O. Both paths check the opened
  file type before truncating that same descriptor. On POSIX, an exchanged
  parent cannot redirect creation or truncation through a new link. Allowed
  links are still resolved by the normal policy walk; the anchored traversal
  operates on their resolved target, not on the original link spelling.
  Windows creation also honors the CRT process mask: masking the owner-write
  bit creates a read-only file, matching native text creation, without changing
  the attributes of an existing file.
- `open_rewrite(path)` is a context manager yielding a blocking, binary,
  writable descriptor on an existing regular file at offset 0, for in-place byte
  rewrites that must keep the file's identity, owner, permission bits, ACL and
  hard links. POSIX may clear the set-user-ID and set-group-ID bits when the
  caller writes or truncates through it, as for any unprivileged write; the
  helper keeps that OS behaviour and does not restore them. It anchors the
  resolved parent hierarchy and opens the non-truncating leaf relative to its
  parent on both POSIX (`dir_fd`) and Windows (`NtCreateFile` relative to the
  pinned `FILE_TRAVERSE` / `FILE_READ_ATTRIBUTES` parent handle with
  `OBJ_DONT_REPARSE`), and never creates: POSIX omits `O_CREAT` and Windows uses
  `FILE_OPEN` without creation fallback, so a leaf removed after resolution
  raises `FileNotFoundError`. The opened file type is
  checked with `fstat` before the descriptor is yielded. The helper closes the
  descriptor on exit, so callers must not close it; wrap it with
  `closefd=False`. Writing, truncating, flushing and any rollback belong to the
  caller; nothing is written or truncated by the helper. There is no newline
  translation on either platform.
- `open_read(path)` is a context manager yielding a blocking, binary, read-only
  descriptor on an existing regular file, opened as `read_bytes` opens it
  (which now reads through it): POSIX opens the leaf no-follow and non-blocking
  relative to the anchored parent, and Windows reads through a duplicate of the
  validated leaf handle. The helper closes the descriptor on exit; a caller
  that keeps the file open longer (to pin its inode, say) `os.dup`s it.
- `utime(path, *, ns)` sets an existing entry's access and modification times,
  found by the normal policy walk. POSIX uses `utimensat` relative to the
  anchored parent without following the leaf, so a leaf swapped for a link
  after the walk sets the link's own times, not its target's. Windows pins the
  parent hierarchy and sets the times by path, without following a leaf
  reparse point where Python supports that. A regular file renamed over the
  leaf after the walk still gets the times, so a caller that holds a verified
  descriptor uses the module-level `futime(fd, ns=...)` instead, which sets
  them through the descriptor (POSIX only; it raises `ENOTSUP` on Windows).
  The root itself is also accepted, under the same rules as `chmod` below.
- `chmod(path, mode)` sets an existing entry's permission bits the same way.
  Where no no-follow `fchmodat` exists (Linux), the leaf is opened `O_PATH`
  without following a link, relative to the anchored parent, and changed
  through that descriptor's `/proc/self/fd` entry. A link found there is
  refused, and one swapped in later is not followed. This needs no access to
  the file itself; without `O_PATH` or `/proc` the call fails with `ENOTSUP`
  instead of using the name. Windows sets the
  read-only attribute by path after pinning the parent hierarchy, without
  following a leaf reparse point on Python 3.13 and later. Both methods also
  accept the root itself, and act only while the root's path still names the
  directory the helper was built on, so a root renamed and replaced since
  construction is refused. Outside Windows they change the root through the
  search-only (or `O_PATH`) descriptor pinned at construction, so like the
  native calls they need no read or search access to the root. Windows changes
  it by path while a verified handle keeps it from being renamed or replaced.
  Callers that hold a descriptor should prefer `os.fchmod`.
- `rewrite_descriptor(fd, content)` (static) replaces the whole content of an
  open descriptor. It is intended only for descriptors returned by
  `open_rewrite`, and does not check where a descriptor came from. It seeks to
  offset 0, writes every byte (retrying short writes), truncates to the new
  length after writing, then `fsync`s, adding `F_FULLFSYNC` on macOS where the
  filesystem supports it. On POSIX only, an append-mode descriptor is refused
  (`EINVAL`) before anything is written, since its writes ignore the seek and
  the truncate would cut them off. Windows has no such check. Like any write,
  it may clear the set-user-ID and set-group-ID bits on POSIX, and they are not
  restored. It shares that write loop and flush policy with
  `create_private_bytes`, so a caller's in-place rewrite and its private backup
  have the same durability. A failure can leave partial content; restoring it
  is the caller's job.
- `delete(path, recursive=False)` unlinks files/links or removes directories.
  Nonrecursive directory deletion requires an empty directory. The established
  root cannot be deleted. Recursive enumeration and each removal use anchored
  directories. Each deletion borrows the root handle retained at construction,
  checks the currently named root for replacement, and uses that original anchor through
  preflight and all removals. POSIX uses this retained root for component
  classification, link-target reads and resolution, recursive preflight, and
  per-entry revalidation, as well as descriptor-relative enumeration and
  `unlink`/`rmdir`. Canonical pathnames identify root-relative entries but are not
  reopened for metadata or link resolution. Windows verifies the full canonical
  ancestry during root acquisition and then carries native directory handles
  through child opens, metadata queries, link-target reads, and enumeration.
  Removal opens the leaf itself with `DELETE` access and marks that same handle
  with `FileDispositionInfo`; it does not call pathname `unlink` or `rmdir`.
  This does not change the trusted treatment of aliases resolved
  at root establishment. Allowed contained parent links are resolved within the
  retained boundary, and leaf links are still unlinked rather than followed.
  Platforms lacking the required directory-descriptor operations fail with
  `ENOTSUP`, not pathname-only deletion.
  POSIX traversal and removal use search/path-only descriptors (`O_SEARCH` or
  `O_PATH`) where available, including Darwin's native `O_SEARCH` value on Python
  builds that do not expose it, so known entries in write-and-execute-only parents
  can still be removed. Read-capable descriptors are requested only for directories
  being enumerated; systems without search/path-only flags retain read-capable
  traversal. Recursive enumeration still requires directory read permission, and
  removal still requires the operating system's normal directory permissions.
  Preflight opens the enumerated child directly as readable, relative to its
  anchored parent, without a search-only open or `"."` reopening first. An empty
  readable directory therefore does not need its own search permission to be
  removed; accessing children in a nonempty directory still requires search
  permission. The parent still needs the permissions required to remove its
  directory entry.
  On systems using the read-capable fallback, root establishment also requires
  read permission on the root.
  POSIX component resolution and final parent anchoring retain only the current
  traversal descriptor, opening its child before releasing the preceding one.
  Their live descriptor count is bounded independently of operation-path depth,
  in addition to the helper's retained root. Link-target jumps and `..` are
  re-anchored through that root rather than following an opened directory's
  physical parent after a rename. Windows retains native directory handles for
  its child-relative traversal, including during recursive preflight and removal.
  POSIX recursive preflight and mutation use explicit worklists and separate
  eight-directory handle caches. The selected parent and established root remain
  anchored outside those caches. An uncached parent is reacquired component by
  component from the nearest retained prefix with no-follow flags, releasing
  least-recently-used handles as the cache fills. Removed directories are evicted,
  and preflight handles are not reused for mutation. Live descriptors are bounded
  independently of recursive depth, including transient opens and enumeration;
  worklist and complete-plan memory still scale with the selected tree.
  Reacquiring evicted prefixes trades additional opens for that fixed handle
  budget. Total opens can grow with the sum of visited path lengths, rather than
  being unconditionally linear in the directory count. Windows retains its
  native-handle traversal instead of evicting handles needed for child-relative
  operations. The complete plan is still preflighted before any removal.
- `symlink(target, path)` creates a link exclusively. Relative targets are
  interpreted relative to the link parent, not the helper root.

`SymlinkDeniedError`, `PathEscapeError`, and `UnsupportedPathError` derive from
`FileHelperError` and describe policy failures. Missing paths (including
dangling read/update targets), permissions, existing exclusive-create
destinations, non-directory parents, and OS I/O failures retain native Python
exceptions. Nothing prints, warns-and-skips, or exits the CLI. Callers own
translation into their normal command error envelopes.

Only regular files, directories, and explicitly allowed symlinks are supported.
Below the established root, Windows directory junctions and other non-symlink
reparse entries are unsupported and rejected with `UnsupportedPathError` in
**both** policy modes. This includes contained junctions, leaf deletion, and
recursive deletion: preflight rejects them without traversing or removing
them. `allow_symlinks=True` does not authorize junction traversal or deletion.
The trusted root alias boundary may itself resolve through a junction just as
it may through a symlink; this does not authorize junctions below that root.
Read/update cycles and excessive link chains fail explicitly. A recursive
delete includes the entire selected tree; there is no exclusion filter in this
foundation. Future operations with exclusions must inspect only included
entries, not reject a whole project for excluded/unrelated links.

## Safety limits and migration

POSIX reads, exclusive file creation, and text overwrites share one parent
directory walk for capability checks, search flags, no-follow traversal, and
descriptor cleanup. Leaf open flags, file-type validation, and truncation
remain operation-specific.

Reads resolve supported contained links under the existing policy, then open
the resolved hierarchy without following substituted links. POSIX reads use
descriptor-relative directory traversal with `O_DIRECTORY` and `O_NOFOLLOW`.
Directory descriptors use `O_SEARCH` or `O_PATH` where available so searchable
directories need not be listable, including Darwin's native `O_SEARCH` value
when a Python build uses an older SDK that omits the constant. Each superseded
parent is closed as soon as its child is open. The leaf uses `O_NOFOLLOW` and
`O_NONBLOCK`. Windows reads open the canonical root with `FILE_TRAVERSE` and
`FILE_READ_ATTRIBUTES`, then open each resolved child relative to its validated
parent handle with `NtCreateFile`. Directory opens do not request enumeration
access. Relative opens prevent an in-place junction change on an already-open
parent from redirecting the next open; write-sharing restrictions alone cannot
prevent attribute-only reparse updates. Each new handle rejects reparse points,
and handles withhold delete sharing. Reads duplicate the validated leaf handle
into an independently owned descriptor, never reopen its pathname.
Both paths validate the opened file with `fstat` before reading its descriptor,
and release all handles on success or failure. Windows child-open ABI
structures and pointer types are initialized lazily in a Windows-only module
and reused through Python's import cache. This avoids type retention in older
supported Python versions without requiring `ctypes` for POSIX startup.
Handle values and path buffers remain operation-local. Platforms without the
required safe-open primitives fail explicitly rather than fall back to
unchecked pathname reads. A concurrent replacement can fail the read or leave
it reading the already-open original file, but cannot redirect it through a
substituted symlink. This does not freeze file contents against in-place edits.

Preflight detects static policy failures before recursive deletion or parent
creation. Atomic writes recheck the original path before replacement, and
deletion rechecks each accessed entry. Deletion also anchors directory
enumeration and removal so exchanging an accessed parent for a link cannot
redirect those operations. Reopening the absolute root pathname for each entry is
avoided; the established root handle is never rebound to a replacement, even if
device/inode values are reused. POSIX removal stays attached to
the opened directory even if that directory is renamed; validation continues to
inspect that same directory tree. Windows prevents ancestor renames while handles
are held. Concurrent changes may still cause deletion to fail or leave
partial results, and preflight is not a transaction or an immutable tree snapshot.
POSIX leaf removal acts on the current entry in the anchored parent; Windows
removal acts on its opened leaf handle. No operation is a general race-free
sandbox. For operations that still
use validated paths (reads, directory creation, atomic writes, and symlink
creation), portable path checks are **not**
a race-free sandbox: another process can exchange parents or entries between
checks and syscalls, and an I/O failure during mutation can leave partial
results. Protect against concurrent untrusted mutation separately.
Exclusive file creation anchors its resolved parent hierarchy as described
above. On POSIX, renaming an opened directory does not redirect creation to
its replacement: creation stays with the opened directory, even if it is
renamed out of the root. This is not a guarantee of stable namespace membership
under concurrent renames, nor does parent anchoring make every leaf preflight
atomic with the subsequent open.
On Windows, exclusive creation (including `create_private_bytes`) and text
overwrite still open their leaf by pathname after pinning the parent
hierarchy, and `access`, `utime` and `chmod` reach their leaf the same way.
Attribute-only reparse updates can redirect those opens and queries; they do
not have the read path's parent-relative handle protection. `stat` and
`open_rewrite` open each parent and their leaf relative to the pinned parent
handle, matching the read path's protection against parent swaps and
attribute-only reparse updates.
The helper does not constrain subprocesses or third-party code.

Shared infrastructure content writes always use deny mode. The caller retains
its destination preflight, warning/skip decisions, script modes, and file-change
hooks. Development-mode link creation is unchanged. Migrate one owned operation
boundary at a time, carrying original paths and an explicit root/policy into
the helper before any early resolution.
Linked command directories and development-mode registration remain dependent
stages. Tree copying is deferred: install callers must retain selection of
included entries and establish separate trusted source and destination
boundaries. Non-atomic configuration writes preserve legacy metadata semantics.
`overwrite_text` keeps the resolved directory/file objects open, but does not
freeze directory membership on POSIX: an opened directory or file may be
renamed, and the operation continues against that opened object. The trusted
root's OS ancestors remain outside the helper's policy boundary. This is not
a general sandbox against concurrent namespace changes or hard-linked aliases.
Platforms without the required descriptor/handle primitives fail explicitly
rather than falling back to path-based overwrite.

Windows path classification and directory-mode reparse rejection have portable
regression tests. Native Windows path and junction tests also exist and are
skipped on other hosts; running the portable cases on macOS does not validate
Windows filesystem syscalls or junction behavior. Deletion replacement tests
exercise swaps at enumeration and removal boundaries on the native host; Windows
handle-sharing behavior requires a native Windows run. Exclusive-creation tests
cover parent replacement before anchoring and at the final open, along with
native Windows parent-handle pinning and portable handle-lifetime checks;
portable checks do not substitute for native Windows execution.

### Migration guard

The lint job runs `.github/scripts/check_file_helper_migration.py` against
changed Python files in `src/specify_cli`. It reports new or edited direct
filesystem call sites and unchanged call sites newly identifiable as direct
I/O. Pull requests are checked against the first parent of the checked-out
merge commit, so changes already on the base branch are not attributed to the
pull request. The guard recognizes known standard-library I/O functions and
locally traceable `pathlib` receivers; method names alone do not establish
filesystem I/O.
This is not runtime enforcement or whole-program type inference.

Only three modules are exempt: `file_helper.py` implements the primitives,
`_file_handles.py` provides native filesystem operations, `_file_policy.py`
establishes trusted roots and bootstraps policy. The deny-mode policy for
`integration_state.py` does not exempt it from this guard. Existing direct calls
elsewhere are not exempt when their call sites change.
