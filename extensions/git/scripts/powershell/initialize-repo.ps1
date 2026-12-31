#!/usr/bin/env pwsh
# Git extension: initialize-repo.ps1
# Initialize a Git repository with an initial commit.
# Customizable -- replace this script to add .gitignore templates,
# default branch config, git-flow, LFS, signing, etc.
$ErrorActionPreference = 'Stop'

# Find project root
function Find-ProjectRoot {
    param([string]$StartDir)
    $current = Resolve-Path -LiteralPath $StartDir
    while ($true) {
        foreach ($marker in @('.specify', '.git')) {
            if (Test-Path -LiteralPath (Join-Path $current $marker)) {
                return $current
            }
        }
        $parent = Split-Path $current -Parent
        if ($parent -eq $current) { return $null }
        $current = $parent
    }
}

$repoRoot = Find-ProjectRoot -StartDir $PSScriptRoot
if (-not $repoRoot) { $repoRoot = Get-Location }
Set-Location -LiteralPath $repoRoot

# Drop a trailing YAML comment from a scalar value. A "#" inside a quoted value,
# or not preceded by whitespace, is part of the value.
function Remove-YamlComment {
    param([string]$Value)
    if ($Value -match '^("(?:[^"\\]|\\.)*"|''(?:[^'']|'''')*'')\s+#') { return $matches[1] }
    if ($Value -match '^["'']') { return $Value }
    return $Value -replace '(^|\s+)#.*$', ''
}

# Read commit message from extension config, fall back to default
$commitMsg = "[Spec Kit] Initial commit"
$configFile = Join-Path $repoRoot ".specify/extensions/git/git-config.yml"
if (Test-Path -LiteralPath $configFile) {
    foreach ($line in Get-Content -LiteralPath $configFile -Encoding UTF8) {
        if ($line -match '^init_commit_message:\s*(.+)$') {
            $val = (Remove-YamlComment $matches[1]).Trim() -replace '^["'']' -replace '["'']$'
            if ($val) { $commitMsg = $val }
            break
        }
    }
}

# Check if git is available
if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    Write-Warning "[specify] Warning: Git not found; skipped repository initialization"
    exit 0
}

# Check if already a git repo
try {
    git rev-parse --is-inside-work-tree 2>$null | Out-Null
    if ($LASTEXITCODE -eq 0) {
        Write-Warning "[specify] Git repository already initialized; skipping"
        exit 0
    }
} catch { }

# Initialize
# Relax ErrorActionPreference so git warnings on stderr (e.g. CRLF notices)
# do not become terminating errors in Windows PowerShell 5.1; real failures
# are still caught through $LASTEXITCODE.
$savedEAP = $ErrorActionPreference
$ErrorActionPreference = 'Continue'
try {
    $out = git init -q 2>&1 | Out-String
    if ($LASTEXITCODE -ne 0) { throw "git init failed: $out" }
    $out = git add . 2>&1 | Out-String
    if ($LASTEXITCODE -ne 0) { throw "git add failed: $out" }
    # Pass the message in a file: Windows PowerShell 5.1 does not escape
    # double quotes in native arguments, so `-m` split a message such as
    # 'Initial "Spec Kit" setup' into extra pathspecs.
    $msgFile = [System.IO.Path]::GetTempFileName()
    try {
        [System.IO.File]::WriteAllText($msgFile, $commitMsg, (New-Object System.Text.UTF8Encoding($false)))
        $out = git commit --allow-empty -q -F $msgFile 2>&1 | Out-String
    } finally {
        Remove-Item -LiteralPath $msgFile -Force -ErrorAction SilentlyContinue
    }
    if ($LASTEXITCODE -ne 0) { throw "git commit failed: $out" }
} catch {
    Write-Warning "[specify] Error: $_"
    exit 1
} finally {
    $ErrorActionPreference = $savedEAP
}

Write-Host "[OK] Git repository initialized"
