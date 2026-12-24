# AG99live 双架构专项训练准备

这个目录为同一套 AG99live timed-ms 动作数据准备模型训练实验。

- 当前主目标是 Qwen3.5-2B-Base。
- 其他模型配置属于独立实验，不改变 Qwen2B 的数据协议。

训练使用同一个 `train.jsonl`、`validation.jsonl`、`test.jsonl` 和
`split_manifest.jsonl`。数据目标是 `ag99live.timed_ms.v1`，即由 `ms` 和具体轴值组成的
连续动作数组。`duration_weight` 是旧 Qwen 专用协议；`prepare_splits.py` 会先把可转换的旧样本归一化成 timed-ms，并保留转换状态。

## 本机环境

训练代码和数据留在 AG99live。Qwen3.5-2B-Base 已放在
`D:\AG99live-training\models\qwen3.5-2b-base`；本机训练依赖安装到独立 venv，不会改动
AstrBot 环境。

```powershell
Set-Location 'D:\GitHub\AG99live\experiments\dual_architecture'
.\setup_local_training.ps1
```

设置脚本安装 CUDA 13.0 PyTorch、Transformers、bitsandbytes、PEFT 和 FLA。Windows 使用与
PyTorch 2.14 对应的 Triton 3.8 内核。

## 数据准备

当前 bundle 有 2226 条候选。两类映射警告（`mapping_warning`、
`clipped_mapping_warning`）不进入训练；VTS 的五个 take 全部留在训练集，避免同一 take
泄漏到验证集或测试集。Motion Lab 和 DeepSeek 样本按 turn 分组切分。

```powershell
Set-Location 'D:\GitHub\AG99live\experiments\dual_architecture'
.\prepare_dataset.ps1 `
  -Candidates '..\data\timed\training-bundle-mk6-final-v3\candidates.jsonl' `
  -Manifest '..\data\timed\training-bundle-mk6-final-v3\manifest.jsonl' `
  -OutputDir 'data\qwen3.5-2b-timed-ms-v1' `
  -ExcludeQualityTier 'mapping_warning','clipped_mapping_warning' `
  -TrainOnlySource 'vts'
```

数据目标严格验证为 `ag99live.timed_ms.v1`。超长样本会报错，不会静默截断 assistant
目标。当前所有候选仍标记为 `needs_review`，所以协议和切分检查不代表人工语义审核。

## 本机基准和训练

先运行 20 步不保存的吞吐基准。它会输出按完整一轮、验证和测试估算的时间：

```powershell
$python = 'D:\AG99live-training\qwen35-2b-qlora-venv\Scripts\python.exe'
& $python .\train_sft.py `
  --config .\qwen3_5_2b_timed_full.json `
  --model-dir 'D:\AG99live-training\models\qwen3.5-2b-base' `
  --output-dir 'D:\AG99live-training\outputs\qwen3.5-2b-timed-qlora-v1' `
  --benchmark-steps 20
```

配置使用 NF4 4-bit QLoRA、BF16 计算、文本层 LoRA 和 3072 token 上限。只有保守估算不超过
3 小时才运行正式一轮：

```powershell
& $python .\train_sft.py `
  --config .\qwen3_5_2b_timed_full.json `
  --model-dir 'D:\AG99live-training\models\qwen3.5-2b-base' `
  --output-dir 'D:\AG99live-training\outputs\qwen3.5-2b-timed-qlora-v1'
```

## 云端 BF16 全参数训练

如果租用显存充足的 Linux 服务器，使用
`qwen3_5_2b_timed_bf16_full.json`。这份配置明确设置为
`finetuning_method=full`、`quantization_method=none`、`dtype=bf16`；
不要把上面的 QLoRA 配置当成全参数训练配置。它保留梯度检查点、batch 1 和
3072 token 上限，输出目录为 `output/qwen3.5-2b-timed-bf16-v1`。

```bash
cd /root/autodl-tmp/ag99live-training/experiments/dual_architecture
CONFIG=qwen3_5_2b_timed_bf16_full.json bash run_train_qwen.sh
```

全参数 BF16 训练建议单卡 80 GB 显存；48 GB 只能作为经过短基准确认后的下限。
磁盘至少预留 80 GB，建议 100 GB；当前配置 `save_only_model=true`，训练检查点只保留
模型文件，不保存体积很大的优化器状态。

## 云端环境和上传

在本机准备好模型、Linux wheels 和训练脚本后，可以使用已有的 AutoDL SSH 连接上传。
该脚本不会写入密码，SSH 会按本机密钥配置进行认证。

```powershell
Set-Location 'D:\GitHub\AG99live\experiments\dual_architecture'
.\sync_to_autodl.ps1 `
  -LocalRoot 'D:\AG99live-training' `
  -HostName 'connect.cqa1.seetacloud.com' `
  -Port 15391 `
  -UserName root `
  -RemoteRoot '/root/autodl-tmp/ag99live-training' `
  -ModelSet none
```

脚本只同步训练代码和 timed-ms 数据，不再上传旧 wheels、输出目录或基础模型；
基础模型由 AutoDL 上的 ModelScope 下载到 `models\qwen3.5-2b-base`。

AutoDL 保存的自定义镜像包含系统盘，不包含挂载在 `/root/autodl-tmp` 的数据盘。
`setup_autodl.sh` 将环境放在系统盘 `/root/ag99live-envs/qwen3.5-2b`，模型、数据和输出继续放在数据盘。
新实例从保存的镜像启动后，需要重新挂载或同步项目数据；训练依赖不需要重装。

## 云端安装和训练

```bash
cd /root/autodl-tmp/ag99live-training/experiments/dual_architecture
bash setup_autodl.sh
bash run_train_qwen.sh
```

无 GPU 模式下运行 `setup_autodl.sh` 会安装并检查 Python 依赖；挂卡后重新运行一次以确认 BF16 支持。
安装版本记录在 `/root/ag99live-envs/qwen3.5-2b/environment.json` 和
`requirements.freeze.txt` 中。`run_train_qwen.sh` 默认使用 BF16 全参数配置。

如果数据盘上还没有基础模型，执行以下命令从 ModelScope 下载 Qwen3.5-2B-Base：

```bash
MODEL_SET=qwen2 bash bootstrap_instance.sh
```

训练完成后，在同一份测试集上分别运行结构评估：

```bash
/root/ag99live-envs/qwen3.5-2b/bin/python evaluate_sft.py \
  --config qwen3_5_2b_timed_bf16_full.json \
  --max-samples 100 \
  --report output/qwen3.5-2b-timed-bf16-v1/test_generation.json
```

将配置文件替换为 `rwkv7_2_9b_full.json` 后，报告字段保持一致，便于比较 JSON 合法率、动作协议通过率和人工复核样本。

Qwen2B BF16 配置使用全参数更新、梯度检查点和 AdamW。另有 NF4 4-bit QLoRA 配置用于独立实验。
训练入口会在加载模型前检查
`dataset_info.json` 和每条 timed-ms 目标，旧协议数据会直接失败。

RWKV7 的全参数脚本是实验路径：它使用模型随附的 PyTorch runtime，不是官方推荐的高效微调入口。
脚本会传递 `attention_mask`、对支持的 runtime 启用 gradient checkpointing，并默认只对二维及以上
矩阵参数施加 weight decay；84GB 卡的默认配置是 batch 1、2048 token、梯度累积 16。官方社区更推荐
RWKV-PEFT 的 State Tuning 或 LoRA：State Tuning 使用 `--peft state --op fla`，LoRA 使用 CUDA operator，
两者都应配合 gradient checkpointing。若目标是研究循环状态能力，优先采用 State Tuning；不要把当前
全参数 runtime 脚本的 OOM 结果当成 RWKV 架构本身的显存结论。

当前脚本不会在数据不完整时自动补数据，也不会把两个模型的输出互相蒸馏。训练轮数和学习率只由各自配置控制，最终比较使用同一测试集和统一的动作协议检查。
