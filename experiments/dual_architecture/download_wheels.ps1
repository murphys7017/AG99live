param(
    [string]$Root = 'D:\AG99live-training'
)

$ErrorActionPreference = 'Stop'
$scriptRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$wheelDir = Join-Path $Root 'packages\wheels'
New-Item -ItemType Directory -Force -Path $wheelDir | Out-Null

$specs = @(
    'transformers==5.24.1',
    'accelerate>=1.12,<2',
    'safetensors>=0.6,<1',
    'bitsandbytes>=0.49,<1',
    'numpy>=2,<3',
    'PyYAML>=6,<7',
    'filelock>=3,<4',
    'huggingface-hub>=0.30,<2',
    'packaging>=23,<27',
    'psutil>=5,<8',
    'regex>=2024,<2027',
    'requests>=2,<3',
    'tokenizers>=0.21,<1',
    'tqdm>=4,<5'
)
foreach ($spec in $specs) {
    $platform = if ($spec -like 'bitsandbytes*') {
        'manylinux_2_24_x86_64'
    } else {
        'manylinux2014_x86_64'
    }
    python -m pip download `
        --dest $wheelDir `
        --no-deps `
        --only-binary=:all: `
        --platform $platform `
        --python-version 3.11 `
        --implementation cp `
        --abi cp311 `
        $spec
    if ($LASTEXITCODE -ne 0) { throw "Linux dependency wheel download failed for $spec." }
}

Write-Output "Linux wheels staged under $wheelDir"
