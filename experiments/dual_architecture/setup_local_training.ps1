param(
    [string]$TrainingRoot = 'D:\AG99live-training',
    [string]$PythonVersion = '3.12'
)

$ErrorActionPreference = 'Stop'
$uv = Get-Command uv -ErrorAction SilentlyContinue
if (-not $uv) { throw 'uv was not found.' }

$scriptRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$venvPath = Join-Path $TrainingRoot 'qwen35-2b-qlora-venv'
$python = Join-Path $venvPath 'Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) {
    & $uv.Source venv --python $PythonVersion $venvPath
    if ($LASTEXITCODE -ne 0) { throw 'Training virtual environment creation failed.' }
}

& $uv.Source pip install --python $python 'torch==2.14.1' `
    --index-url 'https://download.pytorch.org/whl/cu130'
if ($LASTEXITCODE -ne 0) { throw 'CUDA PyTorch installation failed.' }

& $uv.Source pip install --python $python `
    --requirement (Join-Path $scriptRoot 'requirements-training.txt')
if ($LASTEXITCODE -ne 0) { throw 'Training package installation failed.' }

& $python -c "import torch, transformers, peft, bitsandbytes; print('torch', torch.__version__, 'cuda', torch.cuda.is_available()); print('transformers', transformers.__version__); print('peft', peft.__version__); print('bitsandbytes', bitsandbytes.__version__)"
if ($LASTEXITCODE -ne 0) { throw 'Training environment verification failed.' }
