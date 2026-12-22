#!/usr/bin/env bash

set -e

SCRIPT_DIR="$(CDPATH="" cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
source "$SCRIPT_DIR/common.sh"

JSON_MODE=false
TEMPLATE_NAME=""

for arg in "$@"; do
    case "$arg" in
        --json) JSON_MODE=true ;;
        --help|-h)
            echo "Usage: $0 <template-name> [--json]"
            exit 0
            ;;
        -*)
            echo "ERROR: Unknown option '$arg'" >&2
            exit 1
            ;;
        *)
            if [[ -n "$TEMPLATE_NAME" ]]; then
                echo "ERROR: Unexpected argument '$arg'" >&2
                exit 1
            fi
            TEMPLATE_NAME="$arg"
            ;;
    esac
done

if [[ -z "$TEMPLATE_NAME" ]]; then
    echo "ERROR: Template name is required" >&2
    exit 1
fi

REPO_ROOT=$(get_repo_root)
if TEMPLATE_CONTENT=$(resolve_template_content "$TEMPLATE_NAME" "$REPO_ROOT"; status=$?; printf x; exit "$status"); then
    TEMPLATE_CONTENT="${TEMPLATE_CONTENT%x}"
else
    echo "ERROR: Could not resolve required $TEMPLATE_NAME from the template override stack for $REPO_ROOT" >&2
    exit 1
fi

# PROJECT_ROOT is consumed by native file tools, not by this shell. Git for
# Windows (MSYS/Cygwin) reports shell-local paths such as /tmp/..., which
# native tools resolve against a different root, so emit a native path there.
# cygpath does not exist on Linux, macOS or WSL, where the path is already usable.
PROJECT_ROOT_OUT="$REPO_ROOT"
if command -v cygpath >/dev/null 2>&1; then
    PROJECT_ROOT_OUT=$(cygpath -m -- "$REPO_ROOT" 2>/dev/null) || PROJECT_ROOT_OUT="$REPO_ROOT"
fi

if $JSON_MODE; then
    if has_jq; then
        jq -cn \
            --arg template_name "$TEMPLATE_NAME" \
            --arg template_content "$TEMPLATE_CONTENT" \
            --arg project_root "$PROJECT_ROOT_OUT" \
            '{TEMPLATE_NAME:$template_name,TEMPLATE_CONTENT:$template_content,PROJECT_ROOT:$project_root}'
    else
        printf '{"TEMPLATE_NAME":"%s","TEMPLATE_CONTENT":"%s","PROJECT_ROOT":"%s"}\n' \
            "$(json_escape "$TEMPLATE_NAME")" "$(json_escape "$TEMPLATE_CONTENT")" \
            "$(json_escape "$PROJECT_ROOT_OUT")"
    fi
else
    printf '%s' "$TEMPLATE_CONTENT"
fi
