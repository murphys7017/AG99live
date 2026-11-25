param(
    [Parameter(Mandatory = $true)]
    [string]$Candidates,
    [string]$Manifest,
    [string]$OutputDir = 'data\architecture-comparison-v3',
    [int]$Seed = 20261125
)

$ErrorActionPreference = 'Stop'
$scriptRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$python = Get-Command python -ErrorAction SilentlyContinue
if (-not $python) { throw 'python was not found.' }

$arguments = @(
    (Join-Path $scriptRoot 'prepare_splits.py'),
    '--input', $Candidates,
    '--output-dir', $OutputDir,
    '--seed', "$Seed"
)
if ($Manifest) { $arguments += @('--manifest', $Manifest) }
& $python.Source @arguments
if ($LASTEXITCODE -ne 0) { throw 'Dataset preparation failed.' }
