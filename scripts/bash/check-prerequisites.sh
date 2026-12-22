#!/usr/bin/env bash

# Consolidated prerequisite checking script
#
# This script provides unified prerequisite checking for Spec-Driven Development workflow.
# It replaces the functionality previously spread across multiple scripts.
#
# Usage: ./check-prerequisites.sh [OPTIONS]
#
# OPTIONS:
#   --json              Output in JSON format
#   --require-spec      Require spec.md to exist (for analysis phase)
#   --require-tasks     Require tasks.md to exist (for implementation phase)
#   --include-tasks     Include tasks.md in AVAILABLE_DOCS list
#   --paths-only        Only output path variables (no validation)
#   --template NAME     Include composed template content in JSON output
#   --help, -h          Show help message
#
# OUTPUTS:
#   JSON mode: {"FEATURE_DIR":"...", "AVAILABLE_DOCS":["..."]}
#   Text mode: FEATURE_DIR:... \n AVAILABLE_DOCS: \n ✓/✗ file.md
#   Paths only: REPO_ROOT: ... \n BRANCH: ... \n FEATURE_DIR: ... etc.

set -e

# Parse command line arguments
JSON_MODE=false
REQUIRE_SPEC=false
REQUIRE_TASKS=false
INCLUDE_TASKS=false
PATHS_ONLY=false
TEMPLATE_NAME=""

while [[ $# -gt 0 ]]; do
    case "$1" in
        --json)
            JSON_MODE=true
            ;;
        --require-spec)
            REQUIRE_SPEC=true
            ;;
        --require-tasks)
            REQUIRE_TASKS=true
            ;;
        --include-tasks)
            INCLUDE_TASKS=true
            ;;
        --paths-only)
            PATHS_ONLY=true
            ;;
        --template)
            shift
            if [[ $# -eq 0 ]]; then
                echo "ERROR: --template requires a template name" >&2
                exit 1
            fi
            TEMPLATE_NAME="$1"
            ;;
        --help|-h)
            cat << 'EOF'
Usage: check-prerequisites.sh [OPTIONS]

Consolidated prerequisite checking for Spec-Driven Development workflow.

OPTIONS:
  --json              Output in JSON format
  --require-spec      Require spec.md to exist (for analysis phase)
  --require-tasks     Require tasks.md to exist (for implementation phase)
  --include-tasks     Include tasks.md in AVAILABLE_DOCS list
  --paths-only        Only output path variables (no prerequisite validation)
  --template NAME     Include composed template content in JSON output
  --help, -h          Show this help message

EXAMPLES:
  # Check task prerequisites (plan.md required)
  ./check-prerequisites.sh --json

  # Check implementation prerequisites (plan.md + tasks.md required)
  ./check-prerequisites.sh --json --require-tasks --include-tasks

  # Get feature paths only (no validation)
  ./check-prerequisites.sh --paths-only

EOF
            exit 0
            ;;
        *)
            echo "ERROR: Unknown option '$1'. Use --help for usage information." >&2
            exit 1
            ;;
    esac
    shift
done

# Source common functions
SCRIPT_DIR="$(CDPATH="" cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$SCRIPT_DIR/common.sh"

# Get feature paths.
# In --paths-only mode this is pure resolution, so pass --no-persist to opt out
# of the feature.json write side effect (issue #3025).
if $PATHS_ONLY; then
    _paths_output=$(get_feature_paths --no-persist) || { echo "ERROR: Failed to resolve feature paths" >&2; exit 1; }
else
    _paths_output=$(get_feature_paths) || { echo "ERROR: Failed to resolve feature paths" >&2; exit 1; }
fi
eval "$_paths_output"
unset _paths_output

# If paths-only mode, output paths and exit (no validation)
if $PATHS_ONLY; then
    # This read-only resolution is the only place that treats a saved pointer to a
    # directory that is gone (renumbered or deleted specs dir) as no feature
    # context (#5566). setup-plan and setup-tasks keep their historical
    # create-the-directory behavior, and an explicit SPECIFY_FEATURE_DIRECTORY
    # may still name a directory that does not exist yet. Fail before printing
    # any path so callers never see FEATURE_DIR under a missing directory.
    # The stale-pointer guard below only ever fires for a saved pointer - no
    # explicit SPECIFY_FEATURE_DIRECTORY and .specify/feature.json still on disk -
    # so every feature-directory access stays inside that condition.
    #
    # A bare [[ ! -d ]] cannot tell a directory that is gone from one that
    # cannot be probed, and an inaccessible saved directory must not be
    # reported as missing (#5667). [[ ]] has no errno, so classify the way
    # the Python twin does with stat(): probe the saved path with the
    # external stat command and let the kernel's errno decide. Heuristics
    # cannot cover this: a leaf of 150 'e-acute' is 300 UTF-8 bytes (over
    # NAME_MAX on byte-limited filesystems) yet only 150 *characters*, and a
    # symlink whose target sits behind a directory without search permission
    # fails every [[ ]] probe on the link itself while stat() follows the
    # target and reports the real error. The probe appends a slash so the
    # kernel resolves the final component as a directory: BSD stat(1) falls
    # back on lstat(2) when -L cannot follow a link (a dangling one, or one
    # whose target it cannot reach), which would hide the very errno we
    # need, while "link/" is always resolved through the link by the kernel.
    # The C-locale strerror text then decides, with the test inverted like
    # the Python twin (any OSError other than FileNotFoundError and
    # NotADirectoryError is access): only "No such file or directory"
    # (ENOENT) and "Not a directory" (ENOTDIR) are a stale pointer ->
    # missing; every other failed stat reason means the directory cannot
    # be probed -> access. The access bucket covers Permission denied (an
    # ancestor denies search permission), File name too long (NAME_MAX is
    # byte-based, so multibyte names are caught), Too many levels of
    # symbolic links (a link loop; the Python twin's stat() raises ELOOP as
    # a plain OSError, which it also reports as access), and the kernel
    # I/O failures the strerror text carries through (Input/output error,
    # Stale file handle, ...), which a positive allow-list of strerror
    # strings used to misclassify as missing. If the stat command is
    # unavailable, fall back to the component walk below: it cannot see
    # errno, so it stays best-effort.
    _specify_classify_dir() {
        _specify_dir_state="present"
        _specify_dir_reason=""
        local path=$1
        if [[ -z "$path" ]]; then
            _specify_dir_state="missing"
            return 0
        fi
        if ! command -v stat >/dev/null 2>&1; then
            _specify_classify_dir_walk "$path"
            return 0
        fi
        local stat_stderr
        if stat_stderr=$(LC_ALL=C stat -L -- "$path/" 2>&1 >/dev/null); then
            # The kernel resolved the path to a directory although the
            # [[ -d ]] guard above disagreed (a racing replacement, say):
            # like the Python twin, take stat() as authoritative and let
            # the caller print the paths.
            return 0
        fi
        # stat writes "stat: <path>: stat: <strerror>" (BSD) or
        # "stat: cannot statx '<path>': <strerror>" (GNU); the strerror is
        # whatever follows the last ": ".
        local reason="${stat_stderr##*: }"
        case $reason in
            "No such file or directory"|"Not a directory")
                _specify_dir_state="missing"
                ;;
            *)
                _specify_dir_state="access"
                _specify_dir_reason="$reason"
                ;;
        esac
    }
    # Best-effort fallback for environments without the stat command: walk
    # the components in the order the kernel resolves them and use the cheap
    # [[ ]] probes. Without errno this cannot match stat() everywhere (a
    # multibyte overlong leaf is counted in characters here, and a symlink
    # target that cannot be followed counts as missing), but stat ships on
    # every supported platform (macOS, Linux, Git-Bash), so this only runs
    # where errno was never available anyway.
    _specify_classify_dir_walk() {
        local path=$1
        local prefix="" rest="$path" comp full
        if [[ "$rest" == /* ]]; then
            prefix="/"
            while [[ "$rest" == /* ]]; do
                rest="${rest#/}"
            done
        fi
        while [[ -n "$rest" ]]; do
            comp="${rest%%/*}"
            if [[ "$rest" == */* ]]; then
                rest="${rest#*/}"
            else
                rest=""
            fi
            if [[ -z "$comp" ]]; then
                continue
            fi
            full="${prefix}${comp}"
            if [[ -d "$full" ]]; then
                if [[ ! -x "$full" ]]; then
                    _specify_dir_state="access"
                    _specify_dir_reason="Permission denied"
                    return 0
                fi
            elif [[ ${#comp} -gt 255 ]]; then
                # Past NAME_MAX the component cannot exist on any supported
                # filesystem, so stat() fails with ENAMETOOLONG, not ENOENT.
                # Only a character-count fallback when stat is unavailable;
                # the stat probe above catches the byte-based truth.
                _specify_dir_state="access"
                _specify_dir_reason="File name too long"
                return 0
            elif [[ -n "$rest" ]]; then
                # A middle component that is not an existing directory stops
                # resolution before the leaf: ENOENT or ENOTDIR.
                _specify_dir_state="missing"
                return 0
            else
                # The leaf does not resolve to a directory: absent, a regular
                # file, or a symlink that does not resolve (dangling or loop).
                _specify_dir_state="missing"
                return 0
            fi
            prefix="${full}/"
        done
    }
    if [[ -z "${SPECIFY_FEATURE_DIRECTORY:-}" ]] \
        && [[ -f "$REPO_ROOT/.specify/feature.json" ]] \
        && [[ ! -d "$FEATURE_DIR" ]]; then
        _specify_classify_dir "$FEATURE_DIR"
        if [[ "$_specify_dir_state" == "access" ]]; then
            echo "ERROR: Cannot access feature directory $FEATURE_DIR: $_specify_dir_reason. Fix the permissions or set SPECIFY_FEATURE_DIRECTORY." >&2
            exit 1
        fi
        if [[ "$_specify_dir_state" == "missing" ]]; then
            echo "ERROR: Feature directory not found. Set SPECIFY_FEATURE_DIRECTORY or run the specify command to create .specify/feature.json." >&2
            exit 1
        fi
        # A present verdict means the stat probe inside the classifier
        # resolved the directory even though the [[ ! -d ]] guard above
        # ran while it was gone (the directory was recreated between the
        # two probes, or the walk saw it): like the Python twin, take
        # stat() as authoritative and fall through to printing the paths.
    fi
    if $JSON_MODE; then
        # Minimal JSON paths payload (no validation performed)
        if has_jq; then
            jq -cn \
                --arg repo_root "$REPO_ROOT" \
                --arg branch "$CURRENT_BRANCH" \
                --arg feature_dir "$FEATURE_DIR" \
                --arg feature_spec "$FEATURE_SPEC" \
                --arg impl_plan "$IMPL_PLAN" \
                --arg tasks "$TASKS" \
                '{REPO_ROOT:$repo_root,BRANCH:$branch,FEATURE_DIR:$feature_dir,FEATURE_SPEC:$feature_spec,IMPL_PLAN:$impl_plan,TASKS:$tasks}'
        else
            printf '{"REPO_ROOT":"%s","BRANCH":"%s","FEATURE_DIR":"%s","FEATURE_SPEC":"%s","IMPL_PLAN":"%s","TASKS":"%s"}\n' \
                "$(json_escape "$REPO_ROOT")" "$(json_escape "$CURRENT_BRANCH")" "$(json_escape "$FEATURE_DIR")" "$(json_escape "$FEATURE_SPEC")" "$(json_escape "$IMPL_PLAN")" "$(json_escape "$TASKS")"
        fi
    else
        echo "REPO_ROOT: $REPO_ROOT"
        echo "BRANCH: $CURRENT_BRANCH"
        echo "FEATURE_DIR: $FEATURE_DIR"
        echo "FEATURE_SPEC: $FEATURE_SPEC"
        echo "IMPL_PLAN: $IMPL_PLAN"
        echo "TASKS: $TASKS"
    fi
    exit 0
fi

# Validate required directories and files
if [[ ! -d "$FEATURE_DIR" ]]; then
    echo "ERROR: Feature directory not found: $FEATURE_DIR" >&2
    echo "Run $(format_speckit_command specify "$REPO_ROOT") first to create the feature structure." >&2
    exit 1
fi

if [[ ! -f "$IMPL_PLAN" ]]; then
    echo "ERROR: plan.md not found in $FEATURE_DIR" >&2
    echo "Run $(format_speckit_command plan "$REPO_ROOT") first to create the implementation plan." >&2
    exit 1
fi

if [[ ! -s "$IMPL_PLAN" ]]; then
    echo "ERROR: plan.md is empty in $FEATURE_DIR" >&2
    echo "Populate it, or remove the empty file and rerun $(format_speckit_command plan "$REPO_ROOT") with a valid plan template." >&2
    exit 1
fi

# Check for spec.md if required
if $REQUIRE_SPEC && [[ ! -f "$FEATURE_SPEC" ]]; then
    echo "ERROR: spec.md not found in $FEATURE_DIR" >&2
    echo "Run $(format_speckit_command specify "$REPO_ROOT") first to create the feature specification." >&2
    exit 1
fi

# Check for tasks.md if required
if $REQUIRE_TASKS && [[ ! -f "$TASKS" ]]; then
    echo "ERROR: tasks.md not found in $FEATURE_DIR" >&2
    echo "Run $(format_speckit_command tasks "$REPO_ROOT") first to create the task list." >&2
    exit 1
fi

# Build list of available documents
docs=()

# Always check these optional docs
[[ -f "$RESEARCH" ]] && docs+=("research.md")
[[ -f "$DATA_MODEL" ]] && docs+=("data-model.md")

# Check contracts directory (only if it exists and has files)
if [[ -d "$CONTRACTS_DIR" ]] && [[ -n "$(ls -A "$CONTRACTS_DIR" 2>/dev/null)" ]]; then
    docs+=("contracts/")
fi

[[ -f "$QUICKSTART" ]] && docs+=("quickstart.md")

# Include tasks.md if requested and it exists
if $INCLUDE_TASKS && [[ -f "$TASKS" ]]; then
    docs+=("tasks.md")
fi

TEMPLATE_CONTENT=""
if [[ -n "$TEMPLATE_NAME" ]]; then
    if TEMPLATE_CONTENT=$(resolve_template_content "$TEMPLATE_NAME" "$REPO_ROOT"; status=$?; printf x; exit "$status"); then
        TEMPLATE_CONTENT="${TEMPLATE_CONTENT%x}"
    else
        echo "ERROR: Could not resolve required $TEMPLATE_NAME from the template override stack for $REPO_ROOT" >&2
        exit 1
    fi
fi

# Output results
if $JSON_MODE; then
    # Build JSON array of documents
    if has_jq; then
        if [[ ${#docs[@]} -eq 0 ]]; then
            json_docs="[]"
        else
            json_docs=$(printf '%s\n' "${docs[@]}" | jq -R . | jq -s .)
        fi
        if [[ -n "$TEMPLATE_NAME" ]]; then
            jq -cn \
                --arg feature_dir "$FEATURE_DIR" \
                --argjson docs "$json_docs" \
                --arg template_content "$TEMPLATE_CONTENT" \
                '{FEATURE_DIR:$feature_dir,AVAILABLE_DOCS:$docs,TEMPLATE_CONTENT:$template_content}'
        else
            jq -cn \
                --arg feature_dir "$FEATURE_DIR" \
                --argjson docs "$json_docs" \
                '{FEATURE_DIR:$feature_dir,AVAILABLE_DOCS:$docs}'
        fi
    else
        if [[ ${#docs[@]} -eq 0 ]]; then
            json_docs="[]"
        else
            json_docs=$(for d in "${docs[@]}"; do printf '"%s",' "$(json_escape "$d")"; done)
            json_docs="[${json_docs%,}]"
        fi
        if [[ -n "$TEMPLATE_NAME" ]]; then
            printf '{"FEATURE_DIR":"%s","AVAILABLE_DOCS":%s,"TEMPLATE_CONTENT":"%s"}\n' \
                "$(json_escape "$FEATURE_DIR")" "$json_docs" "$(json_escape "$TEMPLATE_CONTENT")"
        else
            printf '{"FEATURE_DIR":"%s","AVAILABLE_DOCS":%s}\n' "$(json_escape "$FEATURE_DIR")" "$json_docs"
        fi
    fi
else
    # Text output
    echo "FEATURE_DIR:$FEATURE_DIR"
    echo "AVAILABLE_DOCS:"

    # Show status of each potential document
    check_file "$RESEARCH" "research.md"
    check_file "$DATA_MODEL" "data-model.md"
    check_dir "$CONTRACTS_DIR" "contracts/"
    check_file "$QUICKSTART" "quickstart.md"

    if $INCLUDE_TASKS; then
        check_file "$TASKS" "tasks.md"
    fi
fi
