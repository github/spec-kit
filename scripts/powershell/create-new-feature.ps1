#!/usr/bin/env pwsh
# Create a new feature
[CmdletBinding()]
param(
    [switch]$Json,
    [switch]$AllowExistingBranch,
    [switch]$DryRun,
    [string]$ShortName,
    [Parameter()]
    [string]$Number = '',
    [switch]$Timestamp,
    [switch]$Help,
    [Parameter(Position = 0, ValueFromRemainingArguments = $true)]
    [string[]]$FeatureDescription
)
$ErrorActionPreference = 'Stop'
$maxBranchLength = 244

# Show help if requested
if ($Help) {
    Write-Host "Usage: ./create-new-feature.ps1 [-Json] [-DryRun] [-AllowExistingBranch] [-ShortName <name>] [-Number N] [-Timestamp] <feature description>"
    Write-Host ""
    Write-Host "Options:"
    Write-Host "  -Json               Output in JSON format"
    Write-Host "  -DryRun             Compute feature name and paths without creating directories or files"
    Write-Host "  -AllowExistingBranch  Reuse an existing feature directory if it already exists"
    Write-Host "  -ShortName <name>   Provide a custom short name (2-4 words) for the feature"
    Write-Host "  -Number N           Prefer a feature number (auto-corrected if its specs prefix exists)"
    Write-Host "  -Timestamp          Use timestamp prefix (YYYYMMDD-HHMMSS) instead of sequential numbering"
    Write-Host "  -Help               Show this help message"
    Write-Host ""
    Write-Host "Examples:"
    Write-Host "  ./create-new-feature.ps1 'Add user authentication system' -ShortName 'user-auth'"
    Write-Host "  ./create-new-feature.ps1 'Implement OAuth2 integration for API'"
    Write-Host "  ./create-new-feature.ps1 -Timestamp -ShortName 'user-auth' 'Add user authentication'"
    exit 0
}

# Check if feature description provided
if (-not $FeatureDescription -or $FeatureDescription.Count -eq 0) {
    Write-Error "Usage: ./create-new-feature.ps1 [-Json] [-DryRun] [-AllowExistingBranch] [-ShortName <name>] [-Number N] [-Timestamp] <feature description>"
    exit 1
}

$featureDesc = ($FeatureDescription -join ' ').Trim()

# Validate description is not empty after trimming (e.g., user passed only whitespace)
if ([string]::IsNullOrWhiteSpace($featureDesc)) {
    Write-Error "Error: Feature description cannot be empty or contain only whitespace"
    exit 1
}

function Get-HighestNumberFromSpecs {
    param([string]$SpecsDir)

    [long]$highest = 0
    if (Test-Path -LiteralPath $SpecsDir) {
        Get-ChildItem -LiteralPath $SpecsDir -Directory | ForEach-Object {
            # Match sequential prefixes (>=3 digits), but skip timestamp dirs.
            if ($_.Name -match '^(\d{3,})-' -and $_.Name -notmatch '^\d{8}-\d{6}-') {
                [long]$num = 0
                if ([long]::TryParse($matches[1], [ref]$num) -and $num -gt $highest) {
                    $highest = $num
                }
            }
        }
    }
    return $highest
}

function Test-SpecPrefixInUse {
    param(
        [string]$SpecsDir,
        [string]$FeatureNum
    )

    if (-not (Test-Path -LiteralPath $SpecsDir -PathType Container)) {
        return $false
    }

    return $null -ne (Get-ChildItem -LiteralPath $SpecsDir -Directory -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -like "$FeatureNum-*" } |
        Select-Object -First 1)
}

function ConvertTo-AsciiLower {
    param([string]$Name)

    return [regex]::Replace($Name, '[A-Z]', { param($match) $match.Value.ToLowerInvariant() })
}

function ConvertTo-UnicodeWords {
    param([string]$Name, [string]$Separator)

    $lowerName = ConvertTo-AsciiLower -Name $Name
    return [regex]::Replace($lowerName, '[\uD800-\uDBFF][\uDC00-\uDFFF]|[^\p{L}\p{Nd}]', {
        param($match)
        if ($match.Length -eq 2) {
            $category = [System.Globalization.CharUnicodeInfo]::GetUnicodeCategory($match.Value, 0)
            if ($category.ToString() -match '(Letter|DecimalDigitNumber)$') {
                return $match.Value
            }
        }
        return $Separator
    })
}

function ConvertTo-CleanBranchName {
    param([string]$Name)

    return (ConvertTo-UnicodeWords -Name $Name -Separator '-') -replace '-{2,}', '-' -replace '^-', '' -replace '-$', ''
}

function Get-FittedBranchName {
    param(
        [string]$FeatureNum,
        [string]$BranchSuffix
    )

    $fittedName = "$FeatureNum-$BranchSuffix"
    if ([System.Text.Encoding]::UTF8.GetByteCount($fittedName) -gt $maxBranchLength) {
        $prefixLength = $FeatureNum.Length + 1
        $maxSuffixLength = $maxBranchLength - $prefixLength
        $bytes = [System.Text.Encoding]::UTF8.GetBytes($BranchSuffix)
        $bytesToUse = $maxSuffixLength
        while ($bytesToUse -gt 0 -and ($bytes[$bytesToUse] -band 0xC0) -eq 0x80) {
            $bytesToUse--
        }
        $truncatedSuffix = [System.Text.Encoding]::UTF8.GetString($bytes, 0, $bytesToUse)
        $truncatedSuffix = $truncatedSuffix -replace '-$', ''
        $fittedName = "$FeatureNum-$truncatedSuffix"
    }

    return $fittedName
}
# Load common functions (includes Get-RepoRoot and Resolve-Template)
. "$PSScriptRoot/common.ps1"

# Use common.ps1 functions which prioritize .specify
$repoRoot = Get-RepoRoot

Set-Location -LiteralPath $repoRoot

$specsDir = Join-Path $repoRoot 'specs'
if (-not $DryRun) {
    New-Item -ItemType Directory -Path $specsDir -Force | Out-Null
}

# Function to generate branch name with stop word filtering and length filtering
function Get-BranchName {
    param([string]$Description)

    # Common stop words to filter out
    $stopWords = @(
        'i', 'a', 'an', 'the', 'to', 'for', 'of', 'in', 'on', 'at', 'by', 'with', 'from',
        'is', 'are', 'was', 'were', 'be', 'been', 'being', 'have', 'has', 'had',
        'do', 'does', 'did', 'will', 'would', 'should', 'could', 'can', 'may', 'might', 'must', 'shall',
        'this', 'that', 'these', 'those', 'my', 'your', 'our', 'their',
        'want', 'need', 'add', 'get', 'set'
    )

    # Lowercase ASCII and extract Unicode words, matching the shell variant.
    $cleanName = ConvertTo-UnicodeWords -Name $Description -Separator ' '
    $words = $cleanName -split '\s+' | Where-Object { $_ }

    # Filter words: remove stop words and words shorter than 3 chars (unless they're uppercase acronyms in original)
    $meaningfulWords = @()
    foreach ($word in $words) {
        # Skip stop words
        if ($stopWords -ccontains $word) { continue }

        # Keep Unicode words even when short; ASCII words still need three
        # characters or an uppercase acronym in the original.
        if ($word.Length -ge 3 -or $word -match '[^\x00-\x7F]') {
            $meaningfulWords += $word
        } elseif ($Description -cmatch "(?<![0-9A-Za-z_])$($word.ToUpper())(?![0-9A-Za-z_])") {
            # Keep short words only if they appear as uppercase in original (likely
            # acronyms). Use -cmatch so the comparison is case-sensitive, matching the
            # bash script's case-sensitive grep; -match would be case-insensitive and
            # would keep every short word. The boundaries are spelled out as ASCII
            # because .NET's \b is Unicode-aware, so an accented letter next to the
            # acronym would suppress the match that bash's LC_ALL=C grep still makes.
            $meaningfulWords += $word
        }
    }

    # If we have meaningful words, use first 3-4 of them
    if ($meaningfulWords.Count -gt 0) {
        $maxWords = if ($meaningfulWords.Count -eq 4) { 4 } else { 3 }
        $result = ($meaningfulWords | Select-Object -First $maxWords) -join '-'
        return $result
    } else {
        # Fallback to original logic if no meaningful words found
        $result = ConvertTo-CleanBranchName -Name $Description
        # @() keeps this an array when the description contains only separators.
        $fallbackWords = @(($result -split '-') | Where-Object { $_ } | Select-Object -First 3)
        return [string]::Join('-', $fallbackWords)
    }
}

# Generate branch name
if ($ShortName) {
    # Use provided short name, just clean it up
    $branchSuffix = ConvertTo-CleanBranchName -Name $ShortName
} else {
    # Generate from description with smart filtering
    $branchSuffix = Get-BranchName -Description $featureDesc
}

if (-not $branchSuffix) {
    [Console]::Error.WriteLine("[specify] Warning: Feature name is empty after removing unsupported characters. Use -ShortName with letters or digits (for example, user-auth).")
}

# Treat an explicit empty string as omitted, matching the bash and Python twins.
$hasNumber = $PSBoundParameters.ContainsKey('Number') -and $Number -ne ''

# Warn if -Number and -Timestamp are both specified.
if ($Timestamp -and $hasNumber) {
    [Console]::Error.WriteLine("[specify] Warning: -Number is ignored when -Timestamp is used")
    $Number = ''
}

# Determine branch prefix
if ($Timestamp) {
    $featureNum = Get-Date -Format 'yyyyMMdd-HHmmss'
    $branchName = "$featureNum-$branchSuffix"
} else {
    # Determine branch number from existing feature directories. Auto-detect only
    # when -Number was not supplied; an explicit value (including 0) is honored,
    # matching the bash twin's `[ -z "$BRANCH_NUMBER" ]` check.
    [long]$resolvedNumber = 0
    if (-not $hasNumber) {
        $highestNumber = Get-HighestNumberFromSpecs -SpecsDir $specsDir
        if ($highestNumber -eq [long]::MaxValue) {
            Write-Error "Error: feature number must be between 0 and $([long]::MaxValue), got '9223372036854775808'"
            exit 1
        }
        $resolvedNumber = $highestNumber + 1
    } elseif ($Number -notmatch '^[0-9]+$') {
        Write-Error "Error: -Number must be an unsigned integer, got '$Number'"
        exit 1
    } elseif (-not [long]::TryParse($Number, [ref]$resolvedNumber)) {
        Write-Error "Error: -Number must be between 0 and $([long]::MaxValue), got '$Number'"
        exit 1
    }

    $featureNum = ('{0:000}' -f $resolvedNumber)

    # Treat an explicit number as a preference when its prefix is already used
    # by a feature directory. Auto-detected numbers are already conflict-free.
    $specConflict = $false
    if ($hasNumber -and (Test-Path -LiteralPath $specsDir -PathType Container)) {
        $requestedBranchName = Get-FittedBranchName -FeatureNum $featureNum -BranchSuffix $branchSuffix
        $requestedDir = Join-Path $specsDir $requestedBranchName
        if (-not $AllowExistingBranch -or -not (Test-Path -LiteralPath $requestedDir -PathType Container)) {
            $specConflict = Test-SpecPrefixInUse -SpecsDir $specsDir -FeatureNum $featureNum
        }
    }

    if ($specConflict) {
        $requestedNum = $featureNum
        $highestNumber = Get-HighestNumberFromSpecs -SpecsDir $specsDir
        $resolvedNumber = $highestNumber
        do {
            if ($resolvedNumber -eq [long]::MaxValue) {
                Write-Error "Error: feature number must be between 0 and $([long]::MaxValue), got '9223372036854775808'"
                exit 1
            }
            $resolvedNumber++
            $featureNum = ('{0:000}' -f $resolvedNumber)
        } while (Test-SpecPrefixInUse -SpecsDir $specsDir -FeatureNum $featureNum)
        [Console]::Error.WriteLine("[specify] Warning: -Number $requestedNum conflicts with an existing spec directory; using $featureNum instead")
    }

}

# GitHub enforces a 244-byte limit on branch names
# Validate and truncate if necessary
$originalBranchName = "$featureNum-$branchSuffix"
$branchName = Get-FittedBranchName -FeatureNum $featureNum -BranchSuffix $branchSuffix
if ($branchName -ne $originalBranchName) {
    [Console]::Error.WriteLine("[specify] Warning: Branch name exceeded GitHub's 244-byte limit")
    [Console]::Error.WriteLine("[specify] Original: $originalBranchName ($([System.Text.Encoding]::UTF8.GetByteCount($originalBranchName)) bytes)")
    [Console]::Error.WriteLine("[specify] Truncated to: $branchName ($([System.Text.Encoding]::UTF8.GetByteCount($branchName)) bytes)")
}

$featureDir = Join-Path $specsDir $branchName
$specFile = Join-Path $featureDir 'spec.md'

if (-not $DryRun) {
    # Directory.CreateDirectory and New-Item -Force both succeed when a directory
    # already exists. Use the platform's exclusive mkdir operation instead.
    if (-not ('ExclusiveFeatureDirectory' -as [type])) {
        Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class ExclusiveFeatureDirectory {
    [DllImport("libc", EntryPoint = "mkdir", SetLastError = true)]
    private static extern int UnixMkdir(string path, uint mode);
    [DllImport("kernel32.dll", EntryPoint = "CreateDirectoryW", CharSet = CharSet.Unicode, ExactSpelling = true, SetLastError = true)]
    private static extern bool WindowsMkdir(string path, IntPtr securityAttributes);
    public static string NativePath(string path) {
        if (System.IO.Path.DirectorySeparatorChar != '\\' || path.StartsWith(@"\\?\")) {
            return path;
        }
        string full = System.IO.Path.GetFullPath(path);
        return full.StartsWith(@"\\") ? @"\\?\UNC\" + full.Substring(2) : @"\\?\" + full;
    }
    public static int Create(string path) {
        if (System.IO.Path.DirectorySeparatorChar == '\\') {
            return WindowsMkdir(NativePath(path), IntPtr.Zero) ? 0 : Marshal.GetLastWin32Error();
        }
        return UnixMkdir(path, 511) == 0 ? 0 : Marshal.GetLastWin32Error();
    }
}
'@
    }
    $existsError = if ([IO.Path]::DirectorySeparatorChar -eq '\') { 183 } else { 17 }
    # Resolve before any reuser can see a directory we would need to roll back.
    $content = $null
    if (-not $AllowExistingBranch -or -not [IO.File]::Exists([ExclusiveFeatureDirectory]::NativePath($specFile))) {
        $content = Resolve-TemplateContent -TemplateName 'spec-template' -RepoRoot $repoRoot
    }
    $ownerPrefix = "pwsh-$([Environment]::MachineName)-"
    function Remove-AbandonedReservation([string]$Path) {
        # Only reclaim a local marker whose process has definitely exited.
        # Deleting that unique marker elects a single contender for cleanup.
        try {
            $entries = @([IO.Directory]::GetFileSystemEntries([ExclusiveFeatureDirectory]::NativePath($Path)))
            if ($entries.Count -ne 1) { return $false }
            $name = [IO.Path]::GetFileName($entries[0])
            $pattern = '^' + [regex]::Escape($ownerPrefix) + '([0-9]{1,10})\.[0-9a-f]{32}$'
            if ($name -notmatch $pattern -or ([IO.File]::GetAttributes($entries[0]) -band [IO.FileAttributes]::ReparsePoint)) {
                return $false
            }
            $ownerPid = 0
            if (-not [int]::TryParse($Matches[1], [ref]$ownerPid) -or $ownerPid -le 0) { return $false }
            try {
                [Diagnostics.Process]::GetProcessById($ownerPid).Dispose()
                return $false
            } catch [ArgumentException] {
                [IO.Directory]::Delete($entries[0])
                [IO.Directory]::Delete([ExclusiveFeatureDirectory]::NativePath($Path))
                return $true
            }
        } catch [IO.IOException] { return $false }
    }
    while ($true) {
        if ($AllowExistingBranch -and [IO.Directory]::Exists([ExclusiveFeatureDirectory]::NativePath($featureDir))) {
            break
        }
        $owner = $null
        $conflict = $false
        if (-not $Timestamp) {
            $reservation = Join-Path $specsDir ".$featureNum-reservation"
            $reservationError = [ExclusiveFeatureDirectory]::Create($reservation)
            if ($reservationError -eq $existsError) {
                # Test-Path misses dangling links. Enumerate without following
                # them before treating a collision as an already released lock.
                $entry = Get-ChildItem -LiteralPath $specsDir -Force |
                    Where-Object { $_.Name -eq ".$featureNum-reservation" } |
                    Select-Object -First 1
                if (-not $entry) { continue }
                if (-not $entry.PSIsContainer -or ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
                    Write-Error "Error: Could not reserve feature number $featureNum (OS error $reservationError)"
                }
                if (Remove-AbandonedReservation $reservation) { continue }
                $conflict = $true
            } elseif ($reservationError -ne 0) {
                Write-Error "Error: Could not reserve feature number $featureNum (OS error $reservationError)"
            } else {
                $owner = Join-Path $reservation "$ownerPrefix$PID.$([Guid]::NewGuid().ToString('N'))"
                if ([ExclusiveFeatureDirectory]::Create($owner) -ne 0) {
                    [IO.Directory]::Delete([ExclusiveFeatureDirectory]::NativePath($reservation))
                    Write-Error "Error: Could not record owner of feature number $featureNum"
                }
            }
        }
        try {
            if ($owner) {
                $conflict = (Test-SpecPrefixInUse -SpecsDir $specsDir -FeatureNum $featureNum) -and
                    (-not $AllowExistingBranch -or -not (Test-Path -LiteralPath $featureDir -PathType Container))
            }
            if (-not $conflict) {
                $mkdirError = [ExclusiveFeatureDirectory]::Create($featureDir)
                if ($mkdirError -eq 0) { break }
                if ($mkdirError -ne $existsError -or -not [IO.Directory]::Exists([ExclusiveFeatureDirectory]::NativePath($featureDir))) {
                    Write-Error "Error: Could not create feature directory '$featureDir' (OS error $mkdirError)"
                }
                if ($AllowExistingBranch) { break }
                if ($Timestamp) {
                    Write-Error "Error: Feature directory '$featureDir' already exists. Rerun to get a new timestamp or use a different -ShortName."
                }
            }
        } finally {
            if ($owner) {
                [IO.Directory]::Delete([ExclusiveFeatureDirectory]::NativePath($owner))
                [IO.Directory]::Delete([ExclusiveFeatureDirectory]::NativePath($reservation))
            }
        }
        $highestNumber = Get-HighestNumberFromSpecs -SpecsDir $specsDir
        if ($highestNumber -gt $resolvedNumber) { $resolvedNumber = $highestNumber }
        if ($resolvedNumber -eq [long]::MaxValue) {
            Write-Error "Error: feature number must be between 0 and $([long]::MaxValue), got '9223372036854775808'"
        }
        $resolvedNumber++
        $featureNum = ('{0:000}' -f $resolvedNumber)
        $branchName = Get-FittedBranchName -FeatureNum $featureNum -BranchSuffix $branchSuffix
        $featureDir = Join-Path $specsDir $branchName
        $specFile = Join-Path $featureDir 'spec.md'
    }

    $nativeSpecFile = [ExclusiveFeatureDirectory]::NativePath($specFile)
    if (-not [IO.File]::Exists($nativeSpecFile)) {
        if ($null -ne $content) {
            # Fill the literal [DATE] placeholder with today's local date (#4335).
            # String.Replace is ordinal and literal (no regex, no expansion).
            $today = (Get-Date).ToString('yyyy-MM-dd', [System.Globalization.CultureInfo]::InvariantCulture)
            $content = $content.Replace('[DATE]', $today)
        } else {
            [Console]::Error.WriteLine("Warning: Spec template not found; created empty spec file")
            $content = ''
        }
        # The two-argument File.Move publishes a closed file on the same
        # volume and refuses to overwrite a concurrent winner.
        $stage = [IO.Path]::Combine([ExclusiveFeatureDirectory]::NativePath($featureDir), ".spec-$([Guid]::NewGuid().ToString('N'))")
        $stream = [IO.File]::Open($stage, [IO.FileMode]::CreateNew)
        try {
            try {
                $writer = [IO.StreamWriter]::new($stream, [Text.UTF8Encoding]::new($false))
                try { $writer.Write($content) } finally { $writer.Dispose() }
            } finally { $stream.Dispose() }
            try { [IO.File]::Move($stage, $nativeSpecFile) }
            catch [IO.IOException] {
                if (-not [IO.File]::Exists($nativeSpecFile)) { throw }
            }
        } finally { [IO.File]::Delete($stage) }
    }

    # Persist to .specify/feature.json so downstream commands can find the
    # feature, unless the orchestrator opted out via SPECIFY_FEATURE_NO_PERSIST (#4129).
    if ($env:SPECIFY_FEATURE_NO_PERSIST -ne '1' -and $env:SPECIFY_FEATURE_NO_PERSIST -ne 'true') {
        Save-FeatureJson -RepoRoot $repoRoot -FeatureDirectory $featureDir
    }

    # Set environment variables for the current session
    $env:SPECIFY_FEATURE = $branchName
    $env:SPECIFY_FEATURE_DIRECTORY = $featureDir

    $quotedBranchName = "'" + $branchName.Replace("'", "''") + "'"
    $quotedFeatureDir = "'" + $featureDir.Replace("'", "''") + "'"
    $featureAssignment = '$env:SPECIFY_FEATURE = ' + $quotedBranchName
    $directoryAssignment = '$env:SPECIFY_FEATURE_DIRECTORY = ' + $quotedFeatureDir
    [Console]::Error.WriteLine("# To persist: $featureAssignment")
    [Console]::Error.WriteLine("#              $directoryAssignment")
}

if ($Json) {
    $obj = [PSCustomObject]@{
        BRANCH_NAME = $branchName
        SPEC_FILE = $specFile
        FEATURE_NUM = $featureNum
    }
    if ($DryRun) {
        $obj | Add-Member -NotePropertyName 'DRY_RUN' -NotePropertyValue $true
    }
    $obj | ConvertTo-AsciiJson
} else {
    Write-Output "BRANCH_NAME: $branchName"
    Write-Output "SPEC_FILE: $specFile"
    Write-Output "FEATURE_NUM: $featureNum"
    if (-not $DryRun) {
        Write-Output "# To persist in your shell: $featureAssignment"
        Write-Output "#                           $directoryAssignment"
    }
}
