[CmdletBinding()]
param(
    [Parameter(Mandatory)]
    [ValidatePattern('^[0-9a-f]{40}$')]
    [string]$Commit
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

function Invoke-NativeCommand {
    param(
        [Parameter(Mandatory)]
        [string]$Command,

        [Parameter(Mandatory)]
        [string[]]$Arguments
    )

    & $Command @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "$Command failed with exit code $LASTEXITCODE"
    }
}

function Get-ManagedFiles {
    param(
        [Parameter(Mandatory)]
        [string]$Revision
    )

    $prefix = "astrbot_plugin_ag99live_adapter/"
    $files = & git -C $RepoRoot -c core.quotepath=false ls-tree -r --name-only $Revision -- astrbot_plugin_ag99live_adapter
    if ($LASTEXITCODE -ne 0) {
        throw "Could not list adapter files at commit $Revision"
    }

    return @(
        $files |
            ForEach-Object {
                if ($_.StartsWith($prefix, [StringComparison]::Ordinal)) {
                    $_.Substring($prefix.Length).Replace("\", "/")
                }
            } |
            Where-Object {
                $_ -and
                $_ -notmatch '^debug_exports(/|$)' -and
                $_ -notmatch '^live2ds/[^/]+/ag99(/|$)' -and
                $_ -notmatch '(^|/)(__pycache__|\.git|\.venv|\.pytest_cache|\.ruff_cache|tests)(/|$)' -and
                $_ -notmatch '(^|/)([^/]+\.pyc|pytest\.ini)$'
            } |
            Sort-Object -Unique
    )
}

function Write-Manifest {
    param(
        [Parameter(Mandatory)]
        [string]$Path,

        [Parameter(Mandatory)]
        [AllowEmptyCollection()]
        [string[]]$Files
    )

    $content = [string]::Join("`n", $Files)
    [System.IO.File]::WriteAllText(
        $Path,
        $content,
        [System.Text.UTF8Encoding]::new($false)
    )
}

$RepoRoot = Split-Path -Parent $PSScriptRoot
$Commit = (& git -C $RepoRoot rev-parse --verify --end-of-options "$Commit^{commit}").Trim()
if ($LASTEXITCODE -ne 0 -or $Commit -notmatch '^[0-9a-f]{40}$') {
    throw "Cannot resolve deployment commit."
}

$runnerTemp = $env:RUNNER_TEMP
if ([string]::IsNullOrWhiteSpace($runnerTemp)) {
    $runnerTemp = [System.IO.Path]::GetTempPath()
}

$nonce = [Guid]::NewGuid().ToString("N")
$archivePath = Join-Path $runnerTemp "ag99live-$nonce.tar"
$manifestPath = Join-Path $runnerTemp "ag99live-$nonce.manifest"
$previousManifestPath = Join-Path $runnerTemp "ag99live-$nonce.previous.manifest"
$keyPath = Join-Path $runnerTemp "ag99live-$nonce.key"
$knownHostsPath = Join-Path $PSScriptRoot "deploy_server_known_hosts"
$remote = "aki@192.168.1.3"
$remoteArchive = "/home/aki/apps/.ag99live-deploy-$nonce.tar"
$remoteManifest = "/home/aki/apps/.ag99live-deploy-$nonce.manifest"
$remotePreviousManifest = "/home/aki/apps/.ag99live-deploy-$nonce.previous.manifest"
$remoteScript = "/home/aki/apps/.ag99live-deploy-$nonce.sh"
$sshArguments = @(
    "-i", $keyPath,
    "-p", "22",
    "-o", "BatchMode=yes",
    "-o", "IdentitiesOnly=yes",
    "-o", "StrictHostKeyChecking=yes",
    "-o", "UserKnownHostsFile=$knownHostsPath"
)
$scpArguments = @(
    "-i", $keyPath,
    "-P", "22",
    "-o", "BatchMode=yes",
    "-o", "IdentitiesOnly=yes",
    "-o", "StrictHostKeyChecking=yes",
    "-o", "UserKnownHostsFile=$knownHostsPath"
)

try {
    if ([string]::IsNullOrWhiteSpace($env:ASTRBOT_DEPLOY_SSH_KEY)) {
        throw "The ASTRBOT_DEPLOY_SSH_KEY Actions secret is not configured."
    }
    if (-not (Test-Path -LiteralPath $knownHostsPath -PathType Leaf)) {
        throw "Pinned SSH host keys are missing: $knownHostsPath"
    }

    $keyText = $env:ASTRBOT_DEPLOY_SSH_KEY -replace "`r`n", "`n"
    [System.IO.File]::WriteAllText(
        $keyPath,
        $keyText,
        [System.Text.UTF8Encoding]::new($false)
    )
    $identity = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
    & icacls.exe $keyPath /inheritance:r /grant:r "${identity}:(R)" | Out-Null
    if ($LASTEXITCODE -ne 0) {
        throw "Could not restrict permissions on the temporary SSH key."
    }

    Invoke-NativeCommand -Command "git" -Arguments @(
        "-C", $RepoRoot,
        "archive",
        "--format=tar",
        "--output=$archivePath",
        $Commit,
        "--",
        "astrbot_plugin_ag99live_adapter"
    )

    $currentFiles = Get-ManagedFiles -Revision $Commit
    Write-Manifest -Path $manifestPath -Files $currentFiles

    $previousCommit = (& ssh @sshArguments $remote "if [ -f /home/aki/apps/.ag99live-deployed-commit ]; then cat /home/aki/apps/.ag99live-deployed-commit; fi")
    if ($LASTEXITCODE -ne 0) {
        throw "Could not read the previous AG99live deployment commit."
    }
    $previousCommit = ($previousCommit | Out-String).Trim()
    $previousFiles = @()

    if ($previousCommit -match '^[0-9a-f]{40}$') {
        & git -C $RepoRoot cat-file -e "$previousCommit^{commit}" 2>$null
        if ($LASTEXITCODE -eq 0) {
            $previousFiles = Get-ManagedFiles -Revision $previousCommit
        } else {
            Write-Warning "Previous deployment commit $previousCommit is absent locally. Stale adapter-file cleanup will be skipped."
        }
    }

    Write-Manifest -Path $previousManifestPath -Files $previousFiles

    Invoke-NativeCommand -Command "scp" -Arguments ($scpArguments + @(
        $archivePath,
        "${remote}:$remoteArchive"
    ))
    Invoke-NativeCommand -Command "scp" -Arguments ($scpArguments + @(
        $manifestPath,
        "${remote}:$remoteManifest"
    ))
    Invoke-NativeCommand -Command "scp" -Arguments ($scpArguments + @(
        $previousManifestPath,
        "${remote}:$remotePreviousManifest"
    ))
    Invoke-NativeCommand -Command "scp" -Arguments ($scpArguments + @(
        (Join-Path $PSScriptRoot "deploy_server_remote.sh"),
        "${remote}:$remoteScript"
    ))

    Invoke-NativeCommand -Command "ssh" -Arguments ($sshArguments + @(
        $remote,
        "bash '$remoteScript' '$remoteArchive' '$remoteManifest' '$remotePreviousManifest' '$Commit'"
    ))

    Write-Host "AG99live adapter deployment completed for $Commit."
} finally {
    if (Test-Path -LiteralPath $keyPath) {
        $remoteCleanupCommand = "rm -f -- '$remoteArchive' '$remoteManifest' '$remotePreviousManifest' '$remoteScript'"
        try {
            & ssh @sshArguments $remote $remoteCleanupCommand *> $null
        } catch {
            Write-Verbose "Could not remove any remaining remote temporary deployment files."
        }
    }
    if (Test-Path -LiteralPath $keyPath) {
        Remove-Item -LiteralPath $keyPath -Force
    }
    foreach ($path in @($archivePath, $manifestPath, $previousManifestPath)) {
        if (Test-Path -LiteralPath $path) {
            Remove-Item -LiteralPath $path -Force
        }
    }
}
