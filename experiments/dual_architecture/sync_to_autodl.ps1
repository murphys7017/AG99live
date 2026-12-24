param(
    [string]$LocalRoot = 'D:\AG99live-training',
    [string]$HostName = 'connect.cqa1.seetacloud.com',
    [int]$Port = 15391,
    [string]$UserName = 'root',
    [string]$RemoteRoot = '/root/autodl-tmp/ag99live-training',
    [string]$IdentityFile = 'C:\Users\Administrator\.ssh\autodl_ag99_rsa',
    [ValidateSet('all', 'qwen', 'qwen2', 'qwen4', 'qwen24', 'rwkv', 'none')]
    [string]$ModelSet = 'none'
)

$ErrorActionPreference = 'Stop'
$sshTarget = "$UserName@$HostName"
$sshArgs = @('-p', "$Port")
$scpArgs = @('-P', "$Port")
if ($IdentityFile) {
    $sshArgs += @('-i', $IdentityFile)
    $scpArgs += @('-i', $IdentityFile)
}

& ssh @sshArgs $sshTarget "mkdir -p '$RemoteRoot/experiments/dual_architecture' '$RemoteRoot/experiments/dual_architecture/models' '$RemoteRoot/experiments/dual_architecture/data'"
if ($LASTEXITCODE -ne 0) { throw 'Remote directory creation failed.' }

$scriptRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$uploadEntries = @(
    Get-ChildItem -LiteralPath $scriptRoot -Force |
        Where-Object {
            $_.Name -notin @('__pycache__', '.venv', 'output', 'packages', 'models', 'data')
        }
)
& scp @scpArgs -r `
    $uploadEntries.FullName `
    "$sshTarget`:$RemoteRoot/experiments/dual_architecture/"
if ($LASTEXITCODE -ne 0) { throw 'Training script upload failed.' }

$sharedProtocol = Join-Path $scriptRoot '..\timed_protocol.py'
& scp @scpArgs `
    $sharedProtocol `
    "$sshTarget`:$RemoteRoot/experiments/"
if ($LASTEXITCODE -ne 0) { throw 'Shared timed protocol upload failed.' }

if ((Test-Path (Join-Path $LocalRoot 'models')) -and $ModelSet -ne 'none') {
    $modelNames = switch ($ModelSet) {
        'qwen' { @('qwen3.5-2b-base') }
        'qwen2' { @('qwen3.5-2b-base') }
        'qwen4' { @('qwen3.5-4b-base') }
        'qwen24' { @('qwen3.5-2b-base', 'qwen3.5-4b-base') }
        'rwkv' { @('rwkv7-2.9b-20260805') }
        default { @('qwen3.5-9b-base', 'rwkv7-2.9b-20260805') }
    }
    $modelEntries = @(
        foreach ($modelName in $modelNames) {
            $modelPath = Join-Path (Join-Path $LocalRoot 'models') $modelName
            if (Test-Path $modelPath) { Get-Item -LiteralPath $modelPath }
        }
    )
    if ($modelEntries.Count -eq 0) { throw "No models matched ModelSet=$ModelSet." }
    & scp @scpArgs -r `
        $modelEntries.FullName `
        "$sshTarget`:$RemoteRoot/experiments/dual_architecture/models/"
    if ($LASTEXITCODE -ne 0) { throw 'Model upload failed.' }
}

$dataDir = Join-Path $scriptRoot 'data\qwen3.5-2b-timed-ms-v1'
if (Test-Path $dataDir) {
    & scp @scpArgs -r `
        $dataDir `
        "$sshTarget`:$RemoteRoot/experiments/dual_architecture/data/"
    if ($LASTEXITCODE -ne 0) { throw 'Dataset upload failed.' }
}

Write-Output "Uploaded training bundle to $sshTarget`:$RemoteRoot"
