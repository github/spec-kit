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
    # Walk helper for the guard below: follows the stored reparse target
    # chain one hop at a time (see the platform comment inside the guard).
    function Test-ReparseTargetChain {
        # Walk the stored reparse target chain one hop at a time. Each
        # relative target is resolved against the link's own directory, the
        # way the kernel walks it; a hop cap and the set of already-visited
        # paths classify target cycles and implausibly deep chains as
        # access errors on both platforms (#5667). A hop whose
        # Get-Item cannot find its target means a dangling chain, not a
        # present directory - the old single-hop probe accepted
        # "outer -> inner -> missing" because inner's own link metadata
        # looked valid (#5667).
        param(
            [string]$StartPath,
            $StartItem,
            [ref]$State,
            [ref]$Reason
        )
        $cur = $StartPath
        $curItem = $StartItem
        # Normalized paths of the hops already visited: cycles must not
        # spin, and neither must an implausibly deep chain. On Windows,
        # NTFS/Win32 names are case-insensitive, so "a -> A -> a" is a
        # real cycle and the set must ignore case; on POSIX, names that
        # differ only in case are distinct hops, so compare ordinally -
        # otherwise a dangling non-cyclic chain such as
        # "001-A -> 001-a -> missing" is mistaken for a cycle, unlike
        # bash and the Python twin (which compare case-sensitively).
        $visitedComparer = if ([System.IO.Path]::DirectorySeparatorChar -eq '/') {
            [System.StringComparer]::Ordinal
        } else {
            [System.StringComparer]::OrdinalIgnoreCase
        }
        $visited = [System.Collections.Generic.HashSet[string]]::new(
            $visitedComparer)
        $maxHops = 40
        while ($true) {
            if (-not $visited.Add([System.IO.Path]::GetFullPath($cur)) -or
                $visited.Count -gt $maxHops) {
                # A cycle (or an implausibly deep chain) cannot resolve to a
                # directory on either platform: on POSIX it is the ELOOP
                # bash's stat -L reports, and on Windows it is the only
                # evidence the walk can produce - either way the saved
                # pointer names nothing usable, so report access rather
                # than leaving present standing (#5667).
                $State.Value = 'access'
                if (-not $Reason.Value) {
                    $Reason.Value = "symbolic link chain at $cur is cyclic or too deep"
                }
                break
            }
            if (-not ($curItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint)) {
                # An ordinary item ends the walk. When the walk started from
                # a present verdict (Windows), a chain that ends at a plain
                # file is no feature directory: downgrade to missing. On
                # POSIX the walk only runs after the kernel probe already
                # said missing, so the missing verdict stands either way.
                if ($State.Value -eq 'present' -and -not $curItem.PSIsContainer) {
                    $State.Value = 'missing'
                }
                break
            }
            $linkTarget = $curItem.Target
            if ($linkTarget -is [array]) { $linkTarget = $linkTarget[0] }
            if (-not $linkTarget) {
                # Exotic reparse point with no readable target: on Windows
                # keep Get-Item's container proof (historical behaviour); on
                # POSIX Test-Path has already decided, so missing stands.
                break
            }
            if (-not [System.IO.Path]::IsPathRooted($linkTarget)) {
                # A relative stored target is resolved against the link's
                # own directory, the way the kernel resolves it.
                $linkTarget = Join-Path (Split-Path $cur -Parent) $linkTarget
            }
            $cur = $linkTarget
            try {
                $curItem = Get-Item -LiteralPath $cur -Force -ErrorAction Stop
                # Success: loop on to walk the next hop (or stop at an
                # ordinary item) - do not break here.
            } catch [System.Management.Automation.ItemNotFoundException] {
                $State.Value = 'missing'
                break
            } catch [System.IO.DirectoryNotFoundException] {
                $State.Value = 'missing'
                break
            } catch [System.UnauthorizedAccessException] {
                $State.Value = 'access'
                $Reason.Value = $_.Exception.Message
                break
            } catch [System.IO.IOException] {
                $State.Value = 'access'
                $Reason.Value = $_.Exception.Message
                break
            } catch {
                # An unexpected failure of the probe itself must not turn a
                # reparse point that Get-Item proved into a missing pointer
                # (historical boolean behaviour).
                break
            }
        }
    }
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
        # and the Python twin resolved it (#5667). The proof is split by
        # platform, because no single probe follows the complete chain on both:
        #
        # POSIX (pwsh on Linux/macOS): Test-Path -PathType Container of the
        # ORIGINAL link path is the kernel-resolved probe. PowerShell's
        # existence machinery resolves the path component by component -
        # stored relative targets, ".." segments that cross an intervening
        # symlink, and multi-hop chains all resolve the way bash's
        # `stat -L link/` does, and nothing is normalized lexically
        # beforehand (normalizing "via/../001-real" against the link's own
        # directory would collapse to "specs/001-real" beside the link
        # instead of through it - exactly the bug this guards against). A
        # mode-0111 target still resolves because the probe reads metadata
        # only and never lists the target. Static .NET metadata probes
        # cannot do this job: on Unix
        # [System.IO.Directory]::GetLastWriteTimeUtc strips a trailing "/."
        # and falls back to lstat when stat fails, so a dangling link or a
        # chain into a missing directory reports the *link's own* timestamp
        # and looks present (verified against pwsh 7.7 on macOS).
        # Test-Path answers only "resolves to a container or not": $false
        # covers a dangling chain (missing) but also a target that cannot be
        # probed at all, which the Python twin reports as an access error.
        # So when it says $false, the stored target chain is walked with
        # Get-Item once - the same walk the Windows branch uses - but only
        # to look for an inaccessible hop: UnauthorizedAccessException or
        # IOException there upgrades the verdict to access (bash's
        # non-ENOENT errno); every other walk outcome (dangling, a chain
        # that ends at a file, an exotic targetless reparse point) leaves
        # the missing verdict standing, because Test-Path already resolved
        # the chain through the kernel. A target cycle or an implausibly
        # deep chain also lands on access here, like bash's ELOOP.
        #
        # Windows (Windows PowerShell 5.1 and pwsh on Windows): no
        # kernel-level whole-chain probe is reachable - GetLastWriteTimeUtc
        # on a dangling link returns the *link's* own metadata (FindFirstFile
        # sees the reparse point) and Directory::Exists sees the directory
        # attribute without following - so follow the stored .Target chain
        # hop by hop: each relative target is resolved against the link's
        # own directory, the way the kernel would walk it, and a hop cap
        # plus a set of already-visited paths classify target cycles (or an
        # implausibly deep chain) as access errors on both platforms: a
        # cycle cannot name a resolvable directory, so --paths-only must
        # never print paths under it (#5667). A hop whose Get-Item cannot
        # find its target means a dangling chain, not a present directory -
        # the old single-hop probe accepted "outer -> inner -> missing"
        # because inner's own link metadata looked valid.
        #
        # Like the Python twin, failures are three-state (#5667): an
        # inaccessible saved directory must not be reported as missing.
        # Reparse points that carry no readable target at all (exotic tags
        # such as OneDrive placeholders leave .Target $null) keep Get-Item's
        # container proof and report present on Windows, where that is the
        # only evidence; on POSIX Test-Path has already resolved the chain
        # and decides.
        $featureDirItem = $null
        $featureDirState = 'present'
        $featureDirAccessReason = ''
        # Windows: a path component longer than 255 characters (NTFS/Win32
        # NAME_MAX) cannot name any file or directory - it is not a valid
        # Windows name anywhere. Get-Item does not report it as a
        # name-too-long IOException there; it throws
        # ItemNotFoundException/DirectoryNotFoundException, which the catches
        # below would classify as missing even though the name itself is the
        # problem - the same ENAMETOOLONG territory the POSIX hosts classify
        # as access. Check the saved path's components up front, purely by
        # string length, so the verdict is deterministic on every Windows
        # host (#5667).
        if ([System.IO.Path]::DirectorySeparatorChar -ne '/') {
            foreach ($component in ($paths.FEATURE_DIR -split '[\\/]')) {
                if ($component.Length -gt 255) {
                    $featureDirState = 'access'
                    $featureDirAccessReason = 'File name too long: a path component exceeds the 255-character limit'
                    break
                }
            }
        }
        if ($featureDirState -ne 'access') {
            if ([System.IO.Path]::DirectorySeparatorChar -eq '/') {
                # POSIX: the kernel probe of the SAVED path answers present or
                # missing, before Get-Item is ever consulted. The saved value
                # itself may hold ".." after an intervening symlink, and
                # Get-Item builds a FileSystemInfo whose path collapses ".."
                # lexically against the link's own directory
                # ("specs/via/../001-live" with specs/via -> ../archive/batch
                # is probed as "specs/001-live" beside the link), so both its
                # false present and its false missing name the wrong directory
                # (#5667). On Unix, pwsh's Test-Path -LiteralPath also
                # normalizes a literal path lexically, exactly like
                # Get-Item does (retested on pwsh 7.4.22), so it answers
                # about the wrong directory too, the opposite of bash's
                # `stat -L` and the Python twin's stat(). The kernel is
                # therefore asked directly through a constant /bin/sh
                # command; the path travels only as an argument and is
                # never interpolated into the command text. When the
                # kernel says no container, Get-Item is fetched only to
                # feed the target walk that upgrades missing to access (a
                # cyclic or inaccessible hop); a Get-Item that cannot
                # fetch the true first hop (lexical collapse) leaves the
                # missing verdict standing, which can only differ from
                # bash when such a chain also has an inaccessible hop.
                # The Windows verdict and shape demotion below stay
                # Get-Item-first: Windows path parts normalize ".."
                # lexically themselves, so there the collapse is the OS
                # semantic, not a divergence.
                try {
                    $featureDirPresent = & /bin/sh -c 'if [ -d "$1" ]; then printf present; fi' sh $paths.FEATURE_DIR
                    if ($featureDirPresent -ceq 'present') {
                        $featureDirState = 'present'
                    } else {
                        # The chain does not resolve to a container: dangling
                        # somewhere, a file at the end, or (see the walk) a
                        # hop that cannot be probed at all.
                        $featureDirState = 'missing'
                        try {
                            $featureDirItem = Get-Item -LiteralPath $paths.FEATURE_DIR -Force -ErrorAction Stop
                        } catch [System.UnauthorizedAccessException] {
                            $featureDirItem = $null
                            $featureDirState = 'access'
                            $featureDirAccessReason = $_.Exception.Message
                        } catch [System.IO.IOException] {
                            $featureDirItem = $null
                            $featureDirState = 'access'
                            $featureDirAccessReason = $_.Exception.Message
                        } catch {
                            $featureDirItem = $null
                        }
                        if ($null -ne $featureDirItem -and
                            [bool]($featureDirItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint)) {
                            Test-ReparseTargetChain -StartPath $paths.FEATURE_DIR `
                                -StartItem $featureDirItem `
                                -State ([ref]$featureDirState) `
                                -Reason ([ref]$featureDirAccessReason)
                        }
                    }
                } catch [System.UnauthorizedAccessException] {
                    $featureDirState = 'access'
                    $featureDirAccessReason = $_.Exception.Message
                } catch [System.IO.IOException] {
                    $featureDirState = 'access'
                    $featureDirAccessReason = $_.Exception.Message
                } catch {
                    # An unexpected failure of the probe itself must not
                    # promote anything to present: the kernel never said the
                    # directory exists (historical boolean behaviour).
                    $featureDirState = 'missing'
                }
            } else {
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
                # A reparse point (symlink, junction) has to prove that its
                # stored target chain resolves, and the proof runs regardless
                # of the shape verdict below: an unresolvable chain (dangling,
                # a cycle) makes Get-Item hand back the link itself with
                # PSIsContainer $false, so a shape-first check would bury the
                # cycle as a plain missing pointer before the walk could
                # classify it as access (#5667). The walk only ever upgrades
                # a verdict to access; it never rescues a link whose chain
                # fails to prove a container.
                if ($null -ne $featureDirItem -and
                    [bool]($featureDirItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint)) {
                    # Windows: follow the stored target chain one hop at a
                    # time (see the platform comment above).
                    Test-ReparseTargetChain -StartPath $paths.FEATURE_DIR `
                        -StartItem $featureDirItem `
                        -State ([ref]$featureDirState) `
                        -Reason ([ref]$featureDirAccessReason)
                }
                # Container shape is the last word on a plain present verdict:
                # an ordinary item that is no directory (or a probe that
                # returned nothing) is no feature directory. It runs after the
                # reparse proof so an access verdict from a cycle or an
                # inaccessible hop is not overwritten, and it only ever
                # demotes present.
                if ($featureDirState -eq 'present' -and
                    ($null -eq $featureDirItem -or -not $featureDirItem.PSIsContainer)) {
                    $featureDirState = 'missing'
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
