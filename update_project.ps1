param([switch]$SkipBuild, [switch]$Force)

$ErrorActionPreference = 'Stop'
$projectRoot = $PSScriptRoot

function Invoke-Git([string[]]$Arguments) {
    & git -C $projectRoot @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Git command failed: git $($Arguments -join ' ')" }
}

if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    Write-Output '[INFO] Automatic update skipped: Git is not installed. Starting with the local version.'
    exit 0
}
$gitRoot = & git -C $projectRoot rev-parse --show-toplevel 2>$null
if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace(($gitRoot | Out-String).Trim())) {
    Write-Output '[INFO] Automatic update skipped: this folder is not a Git checkout (release/archive installs cannot self-update). Starting with the local version.'
    exit 0
}
$gitRootPath = (Resolve-Path -LiteralPath ($gitRoot | Out-String).Trim()).Path
$projectRootPath = (Resolve-Path -LiteralPath $projectRoot).Path
if (-not [string]::Equals($gitRootPath.TrimEnd('\\'), $projectRootPath.TrimEnd('\\'), [System.StringComparison]::OrdinalIgnoreCase)) {
    Write-Output '[INFO] Automatic update skipped: run this script from the Git repository root. Starting with the local version.'
    exit 0
}
$changes = & git -C $projectRoot status --porcelain
if ($LASTEXITCODE -ne 0) { throw 'Could not read the Git working tree.' }
if ($changes) {
    Write-Warning 'Uncommitted local changes were found. Update stopped to avoid overwriting them.'
    Write-Output $changes
    exit 2
}

# Updates are approved inside the app by the superuser (Settings ->
# Updates). A launcher start without the approval flag must NOT pull
# new code: it starts the version that is already installed. The flag
# is written by the backend when the superuser approves an update, or
# the apply helper passes -Force after that same approval.
$approvalFlag = Join-Path $projectRoot 'update-approved.flag'
if (-not $Force -and -not (Test-Path -LiteralPath $approvalFlag -PathType Leaf)) {
    Write-Output '[INFO] No approved update pending. Starting the current version.'
    exit 0
}

# An approval flag pins the update to the exact commit the superuser
# approved: the backend writes that commit's full SHA into the flag
# as target_sha. When a flag is present -- whether this run was
# started by a launcher (flag only) or by the apply helper (-Force
# right after the same approval) -- ONLY that commit may be
# installed, even if the branch has since moved ahead; any newer
# commits are simply the next update offer, not part of this one.
# A manual -Force run with NO flag is different: the person at the
# console is the authority, so it keeps updating to the branch tip.
# A flag that cannot be read, parsed or resolved fails closed:
# nothing is merged and the flag is left in place.
$hasApprovalFlag = Test-Path -LiteralPath $approvalFlag -PathType Leaf
$approvedSha = $null
if ($hasApprovalFlag) {
    try {
        $flagData = (Get-Content -LiteralPath $approvalFlag -Raw) | ConvertFrom-Json
        $approvedSha = [string]$flagData.target_sha
    } catch {
        throw 'The update approval flag could not be read or parsed. Update stopped; the flag was left in place.'
    }
    if ($approvedSha -notmatch '^[0-9a-fA-F]{40}$') {
        throw 'The update approval flag has no valid target commit SHA. Update stopped; the flag was left in place.'
    }
}

Invoke-Git @('fetch', 'origin')
$branch = (& git -C $projectRoot branch --show-current).Trim()
if ([string]::IsNullOrWhiteSpace($branch)) { throw 'The current Git branch could not be determined.' }
$remoteBranch = "origin/$branch"
& git -C $projectRoot rev-parse --verify $remoteBranch 2>$null
if ($LASTEXITCODE -ne 0) { throw "Remote branch $remoteBranch was not found." }

$updateTarget = $remoteBranch
if ($hasApprovalFlag) {
    # The approved commit must still exist after the fetch; if the
    # branch history was rewritten it may be gone -- fail closed
    # rather than installing something else in its place.
    $resolvedSha = & git -C $projectRoot rev-parse --verify "$approvedSha^{commit}" 2>$null
    if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace(($resolvedSha | Out-String).Trim())) {
        throw 'The approved update commit was not found after fetching. Update stopped; the flag was left in place.'
    }
    $updateTarget = ($resolvedSha | Out-String).Trim()
}

$counts = (& git -C $projectRoot rev-list --left-right --count "HEAD...$updateTarget").Trim().Split([char[]]" `t", [System.StringSplitOptions]::RemoveEmptyEntries)
$ahead = [int]$counts[0]
$behind = [int]$counts[1]
if ($behind -eq 0) {
    if ($hasApprovalFlag) {
        Write-Output 'This system is already synchronized with the approved update.'
    } else {
        Write-Output 'This system is already synchronized with GitHub.'
    }
    if (Test-Path -LiteralPath $approvalFlag -PathType Leaf) { Remove-Item -LiteralPath $approvalFlag -Force }
    exit 0
}
if ($ahead -gt 0) {
    Write-Output 'The local branch has commits; merging the GitHub update safely.'
    Invoke-Git @('merge', '--no-edit', $updateTarget)
} else {
    Invoke-Git @('merge', '--ff-only', $updateTarget)
}
Write-Output 'Project code updated from GitHub.'

if (-not $SkipBuild) {
    $backendSetup = Join-Path $projectRoot 'backend\first_run_setup.bat'
    if (-not (Test-Path -LiteralPath $backendSetup -PathType Leaf)) { throw 'backend\\first_run_setup.bat was not found.' }
    & $backendSetup
    if ($LASTEXITCODE -ne 0) { throw 'Backend setup or database migrations failed.' }
    Push-Location (Join-Path $projectRoot 'frontend')
    try {
        & npm ci
        if ($LASTEXITCODE -ne 0) { throw 'Frontend dependency installation failed.' }
        & npm run build
        if ($LASTEXITCODE -ne 0) { throw 'Frontend production build failed.' }
    } finally {
        Pop-Location
    }
    Write-Output 'Dependencies, migrations, and the production build are ready.'
}

# The approved update is fully applied; consume the approval flag so
# later starts do not re-apply it. (On failure above, the script has
# already thrown and the flag stays for the next start to retry.)
if (Test-Path -LiteralPath $approvalFlag -PathType Leaf) { Remove-Item -LiteralPath $approvalFlag -Force }
