#!/usr/bin/env pwsh

# Consolidated prerequisite checking script (PowerShell)
#
# This script provides unified prerequisite checking for Spec-Driven Development workflow.
# It replaces the functionality previously spread across multiple scripts.
#
# Usage: ./check-prerequisites.ps1 [OPTIONS]
#
# OPTIONS:
#   -Json               Output in JSON format
#   -RequireSpec        Require spec.md to exist (for analysis phase)
#   -RequireTasks       Require tasks.md to exist (for implementation phase)
#   -IncludeTasks       Include tasks.md in AVAILABLE_DOCS list
#   -PathsOnly          Only output path variables (no validation)
#   -Template NAME      Include composed template content in JSON output
#   -Help, -h           Show help message

[CmdletBinding()]
param(
    [switch]$Json,
    [switch]$RequireSpec,
    [switch]$RequireTasks,
    [switch]$IncludeTasks,
    [switch]$PathsOnly,
    [string]$Template,
    [switch]$Help
)

$ErrorActionPreference = 'Stop'

# Show help if requested
if ($Help) {
    Write-Output @"
Usage: check-prerequisites.ps1 [OPTIONS]

Consolidated prerequisite checking for Spec-Driven Development workflow.

OPTIONS:
  -Json               Output in JSON format
  -RequireSpec        Require spec.md to exist (for analysis phase)
  -RequireTasks       Require tasks.md to exist (for implementation phase)
  -IncludeTasks       Include tasks.md in AVAILABLE_DOCS list
  -PathsOnly          Only output path variables (no prerequisite validation)
  -Template NAME      Include composed template content in JSON output
  -Help, -h           Show this help message

EXAMPLES:
  # Check task prerequisites (plan.md required)
  .\check-prerequisites.ps1 -Json

  # Check implementation prerequisites (plan.md + tasks.md required)
  .\check-prerequisites.ps1 -Json -RequireTasks -IncludeTasks

  # Get feature paths only (no validation)
  .\check-prerequisites.ps1 -PathsOnly

"@
    exit 0
}

# Source common functions
. "$PSScriptRoot/common.ps1"

# Get feature paths.
# In -PathsOnly mode this is pure resolution, so pass -NoPersist to opt out of
# the feature.json write side effect (issue #3025).
if ($PathsOnly) {
    $paths = Get-FeaturePathsEnv -NoPersist
} else {
    $paths = Get-FeaturePathsEnv
}

# If paths-only mode, output paths and exit (no validation)
if ($PathsOnly) {
    # This read-only resolution is the only place that treats a saved pointer to a
    # directory that is gone (renumbered or deleted specs dir) as no feature
    # context (#5566). setup-plan and setup-tasks keep their historical
    # create-the-directory behavior, and an explicit SPECIFY_FEATURE_DIRECTORY may
    # still name a directory that does not exist yet. Fail before printing any
    # path so callers never see FEATURE_DIR under a missing directory.
    # The stale-pointer guard below only ever fires for a saved pointer - no
    # explicit SPECIFY_FEATURE_DIRECTORY and .specify/feature.json still on disk -
    # so keep every feature-directory access inside that condition: an override
    # run (or one with no feature.json, which Get-FeaturePathsEnv already
    # rejected) must not touch the feature directory at all.
    $featureJson = Join-Path $paths.REPO_ROOT '.specify/feature.json'
    if (-not $env:SPECIFY_FEATURE_DIRECTORY -and
        (Test-Path -LiteralPath $featureJson -PathType Leaf)) {
        # Existence probes that look at the path itself cannot decide this:
        # on Windows [System.IO.Directory]::Exists returns true for a dangling
        # directory symlink because it sees the link's directory attribute without
        # following it to the target, and Get-Item likewise hands back the link
        # itself. So require a container-shaped item first. For an ordinary
        # directory that is the whole proof: Get-Item above already stat'ed the
        # path, and listing it would turn traverse-only permissions (mode 0111,
        # no read bit) into a spurious UnauthorizedAccessException that bash and
        # the Python twin do not share (#5667). Only a reparse point (symlink,
        # junction) still has to prove that its target resolves, and the proof
        # must not enumerate the target: a valid link to a traverse-only target
        # (mode 0111, no read bit) cannot be listed, so the old lazy
        # enumeration probe reported such a link as an access error while bash
        # and the Python twin resolved it (#5667). Instead read the stored
        # target - .Target is the reparse data itself (an alias of .NET's
        # LinkTarget on pwsh), which works on a dangling link too, because the
        # link exists even when its target does not - and probe the target
        # path with [System.IO.Directory]::GetLastWriteTimeUtc, which follows
        # the stored pointer like stat() does. Per the .NET documentation it
        # returns the 1601-01-01T00:00:00Z sentinel for a path that does not
        # exist and throws UnauthorizedAccessException / IOException for one
        # it cannot probe, on both Windows PowerShell 5.1 (.NET Framework's
        # FillAttributeInfo zeroes ftLastWriteTime for
        # ERROR_FILE_NOT_FOUND/ERROR_PATH_NOT_FOUND and lets FindFirstFile
        # rethrow anything else, e.g. ERROR_ACCESS_DENIED) and pwsh (.NET's
        # GetAttributeData does the same; the Unix FileStatus layer returns
        # DateTime.FromFileTimeUtc(0) when the target stat fails with
        # ENOENT/ENOTDIR and raises on EACCES). Reading metadata needs no
        # listing permission, so a mode-0111 target still yields a real
        # timestamp and resolves, like bash's stat -L. A real timestamp for
        # something that is not a directory (the target is a file) counts as
        # gone, matching bash's ENOTDIR for `stat -L dir/`. Like the Python
        # twin, failures are three-state (#5667): an inaccessible saved
        # directory must not be reported as missing. Reparse points that
        # carry no readable target at all (exotic tags such as OneDrive
        # placeholders leave .Target $null) keep Get-Item's container proof
        # and report present, the historical boolean behaviour.
        $featureDirItem = $null
        $featureDirState = 'present'
        $featureDirAccessReason = ''
        try {
            $featureDirItem = Get-Item -LiteralPath $paths.FEATURE_DIR -Force -ErrorAction Stop
        } catch [System.Management.Automation.ItemNotFoundException] {
            $featureDirState = 'missing'
        } catch [System.IO.DirectoryNotFoundException] {
            $featureDirState = 'missing'
        } catch [System.UnauthorizedAccessException] {
            $featureDirState = 'access'
            $featureDirAccessReason = $_.Exception.Message
        } catch [System.IO.IOException] {
            $featureDirState = 'access'
            $featureDirAccessReason = $_.Exception.Message
        } catch {
            $featureDirState = 'missing'
        }
        if ($featureDirState -eq 'present' -and
            ($null -eq $featureDirItem -or -not $featureDirItem.PSIsContainer)) {
            $featureDirState = 'missing'
        }
        if ($featureDirState -eq 'present' -and
            [bool]($featureDirItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint)) {
            $linkTarget = $featureDirItem.Target
            if ($linkTarget) {
                if (-not [System.IO.Path]::IsPathRooted($linkTarget)) {
                    # A relative stored target is resolved against the link's
                    # own directory, the way the kernel resolves it.
                    $linkTarget = [System.IO.Path]::GetFullPath(
                        (Join-Path (Split-Path $paths.FEATURE_DIR -Parent) $linkTarget))
                }
                try {
                    $targetStamp = [System.IO.Directory]::GetLastWriteTimeUtc($linkTarget)
                    if ($targetStamp -eq [DateTime]::FromFileTimeUtc(0)) {
                        # Documented sentinel: the target does not exist.
                        $featureDirState = 'missing'
                    } elseif (-not [System.IO.Directory]::Exists($linkTarget)) {
                        # The target resolves to a non-directory (a file);
                        # this metadata check cannot throw, and the
                        # GetLastWriteTimeUtc above already proved the target
                        # is probeable.
                        $featureDirState = 'missing'
                    }
                } catch [System.Management.Automation.ItemNotFoundException] {
                    $featureDirState = 'missing'
                } catch [System.IO.DirectoryNotFoundException] {
                    $featureDirState = 'missing'
                } catch [System.UnauthorizedAccessException] {
                    $featureDirState = 'access'
                    $featureDirAccessReason = $_.Exception.Message
                } catch [System.IO.IOException] {
                    $featureDirState = 'access'
                    $featureDirAccessReason = $_.Exception.Message
                } catch {
                    # An unexpected failure of the probe itself must not turn
                    # a reparse point that Get-Item proved into a missing
                    # pointer (historical boolean behaviour).
                    $featureDirState = 'present'
                }
            }
        }
        if ($featureDirState -eq 'access') {
            [Console]::Error.WriteLine("ERROR: Cannot access feature directory $($paths.FEATURE_DIR): $featureDirAccessReason. Fix the permissions or set SPECIFY_FEATURE_DIRECTORY.")
            exit 1
        }
        if ($featureDirState -eq 'missing') {
            [Console]::Error.WriteLine("ERROR: Feature directory not found. Set SPECIFY_FEATURE_DIRECTORY or run the specify command to create .specify/feature.json.")
            exit 1
        }
    }
    if ($Json) {
        [PSCustomObject]@{
            REPO_ROOT    = $paths.REPO_ROOT
            BRANCH       = $paths.CURRENT_BRANCH
            FEATURE_DIR  = $paths.FEATURE_DIR
            FEATURE_SPEC = $paths.FEATURE_SPEC
            IMPL_PLAN    = $paths.IMPL_PLAN
            TASKS        = $paths.TASKS
        } | ConvertTo-AsciiJson
    } else {
        Write-Output "REPO_ROOT: $($paths.REPO_ROOT)"
        Write-Output "BRANCH: $($paths.CURRENT_BRANCH)"
        Write-Output "FEATURE_DIR: $($paths.FEATURE_DIR)"
        Write-Output "FEATURE_SPEC: $($paths.FEATURE_SPEC)"
        Write-Output "IMPL_PLAN: $($paths.IMPL_PLAN)"
        Write-Output "TASKS: $($paths.TASKS)"
    }
    exit 0
}

# Validate required directories and files
if (-not (Test-Path -LiteralPath $paths.FEATURE_DIR -PathType Container)) {
    [Console]::Error.WriteLine("ERROR: Feature directory not found: $($paths.FEATURE_DIR)")
    $specifyCommand = Format-SpecKitCommand -CommandName 'specify' -RepoRoot $paths.REPO_ROOT
    [Console]::Error.WriteLine("Run $specifyCommand first to create the feature structure.")
    exit 1
}

if (-not (Test-Path -LiteralPath $paths.IMPL_PLAN -PathType Leaf)) {
    [Console]::Error.WriteLine("ERROR: plan.md not found in $($paths.FEATURE_DIR)")
    $planCommand = Format-SpecKitCommand -CommandName 'plan' -RepoRoot $paths.REPO_ROOT
    [Console]::Error.WriteLine("Run $planCommand first to create the implementation plan.")
    exit 1
}

if ((Get-Item -LiteralPath $paths.IMPL_PLAN).Length -eq 0) {
    [Console]::Error.WriteLine("ERROR: plan.md is empty in $($paths.FEATURE_DIR)")
    $planCommand = Format-SpecKitCommand -CommandName 'plan' -RepoRoot $paths.REPO_ROOT
    [Console]::Error.WriteLine(
        "Populate it, or remove the empty file and rerun $planCommand with a valid plan template."
    )
    exit 1
}

# Check for spec.md if required
if ($RequireSpec -and -not (Test-Path -LiteralPath $paths.FEATURE_SPEC -PathType Leaf)) {
    [Console]::Error.WriteLine("ERROR: spec.md not found in $($paths.FEATURE_DIR)")
    $specifyCommand = Format-SpecKitCommand -CommandName 'specify' -RepoRoot $paths.REPO_ROOT
    [Console]::Error.WriteLine("Run $specifyCommand first to create the feature specification.")
    exit 1
}

# Check for tasks.md if required
if ($RequireTasks -and -not (Test-Path -LiteralPath $paths.TASKS -PathType Leaf)) {
    [Console]::Error.WriteLine("ERROR: tasks.md not found in $($paths.FEATURE_DIR)")
    $tasksCommand = Format-SpecKitCommand -CommandName 'tasks' -RepoRoot $paths.REPO_ROOT
    [Console]::Error.WriteLine("Run $tasksCommand first to create the task list.")
    exit 1
}

# Build list of available documents
$docs = @()

# Always check these optional docs
if (Test-Path -LiteralPath $paths.RESEARCH) { $docs += 'research.md' }
if (Test-Path -LiteralPath $paths.DATA_MODEL) { $docs += 'data-model.md' }

# Check contracts directory (only if it exists and has files)
if ((Test-Path -LiteralPath $paths.CONTRACTS_DIR) -and (Get-ChildItem -LiteralPath $paths.CONTRACTS_DIR -ErrorAction SilentlyContinue | Select-Object -First 1)) {
    $docs += 'contracts/'
}

if (Test-Path -LiteralPath $paths.QUICKSTART) { $docs += 'quickstart.md' }

# Include tasks.md if requested and it exists
if ($IncludeTasks -and (Test-Path -LiteralPath $paths.TASKS)) {
    $docs += 'tasks.md'
}

$templateContent = $null
if ($Template) {
    $templateContent = Resolve-TemplateContent -TemplateName $Template -RepoRoot $paths.REPO_ROOT
    if ($null -eq $templateContent) {
        [Console]::Error.WriteLine("ERROR: Could not resolve required $Template from the template override stack for $($paths.REPO_ROOT)")
        exit 1
    }
}

# Output results
if ($Json) {
    # JSON output
    $result = [ordered]@{
        FEATURE_DIR = $paths.FEATURE_DIR
        AVAILABLE_DOCS = $docs
    }
    if ($Template) {
        $result.TEMPLATE_CONTENT = $templateContent
    }
    [PSCustomObject]$result | ConvertTo-AsciiJson
} else {
    # Text output
    Write-Output "FEATURE_DIR:$($paths.FEATURE_DIR)"
    Write-Output "AVAILABLE_DOCS:"

    # Show status of each potential document.
    # These helpers report their line with Write-Output and ALSO return a
    # bool, both on the Success stream, so 'Out-Null' discarded the report
    # line along with the return value and left AVAILABLE_DOCS empty. Drop
    # only the boolean so the per-document lines reach stdout like the
    # bash and Python twins.
    Test-FileExists -Path $paths.RESEARCH -Description 'research.md' | Where-Object { $_ -isnot [bool] }
    Test-FileExists -Path $paths.DATA_MODEL -Description 'data-model.md' | Where-Object { $_ -isnot [bool] }
    Test-DirHasFiles -Path $paths.CONTRACTS_DIR -Description 'contracts/' | Where-Object { $_ -isnot [bool] }
    Test-FileExists -Path $paths.QUICKSTART -Description 'quickstart.md' | Where-Object { $_ -isnot [bool] }

    if ($IncludeTasks) {
        Test-FileExists -Path $paths.TASKS -Description 'tasks.md' | Where-Object { $_ -isnot [bool] }
    }
}
