param(
    [Parameter(Mandatory = $true)]
    [string]$Candidates,
    [string]$Manifest,
    [string]$OutputDir = 'data\architecture-comparison-timed-v1',
    [int]$Seed = 20261125,
    [string[]]$ExcludeQualityTier = @(),
    [string[]]$TrainOnlySource = @()
)

$ErrorActionPreference = 'Stop'
$scriptRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$uv = Get-Command uv -ErrorAction SilentlyContinue
if (-not $uv) { throw 'uv was not found. Python 3.12 is required.' }

$arguments = @(
    (Join-Path $scriptRoot 'prepare_splits.py'),
    '--input', $Candidates,
    '--output-dir', $OutputDir,
    '--seed', "$Seed"
)
if ($Manifest) { $arguments += @('--manifest', $Manifest) }
foreach ($tier in $ExcludeQualityTier) {
    $arguments += @('--exclude-quality-tier', $tier)
}
foreach ($source in $TrainOnlySource) {
    $arguments += @('--train-only-source', $source)
}
& $uv.Source run --no-project --python 3.12 python @arguments
if ($LASTEXITCODE -ne 0) { throw 'Dataset preparation failed.' }
