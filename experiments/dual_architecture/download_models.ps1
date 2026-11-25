param(
    [string]$Root = 'D:\AG99live-training',
    [switch]$SkipQwen,
    [switch]$SkipRwkv
)

$ErrorActionPreference = 'Stop'
$modelRoot = Join-Path $Root 'models'
New-Item -ItemType Directory -Force -Path $modelRoot | Out-Null

if (-not (Get-Command huggingface-cli -ErrorAction SilentlyContinue)) {
    throw 'huggingface-cli was not found. Install huggingface_hub before downloading.'
}

if (-not $SkipQwen) {
    $qwenDir = Join-Path $modelRoot 'qwen3.5-9b-base'
    huggingface-cli download Qwen/Qwen3.5-9B-Base `
        --revision 68c46c4b3498877f3ef123c856ecfde50c39f404 `
        --local-dir $qwenDir `
        --max-workers 4
}

if (-not $SkipRwkv) {
    $rwkvDir = Join-Path $modelRoot 'rwkv7-2.9b-20260805'
    huggingface-cli download RWKV/RWKV7-2.9B-20260805 `
        --revision aae64511841dd32f5235f6bcc7a931c6ef806e6c `
        --local-dir $rwkvDir `
        --max-workers 4
}

Write-Output "Models staged under $modelRoot"
