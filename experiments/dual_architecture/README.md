# AG99live 双架构专项训练准备

这个目录为同一套 AG99live 连续动作数据准备两组独立的全参数 SFT 实验。

- Qwen3.5-9B-Base 作为专项能力基准。
- RWKV7-2.9B-20260805 作为循环架构实验。

两组实验共同使用同一个 `train.jsonl`、`validation.jsonl`、`test.jsonl` 和
`split_manifest.jsonl`。Tokenizer 由各自基础模型加载，学习率和批处理参数写在各自
JSON 配置中。数据目标保持当前协议，也就是由 `ms` 和具体轴值组成的连续动作数组。

## 本机准备模型和依赖

建议把大文件放到空间充足的磁盘，例如 `D:\AG99live-training`。

```powershell
Set-Location 'C:\Users\Administrator\Documents\GitHub\AG99live\experiments\dual_architecture'
.\download_models.ps1 -Root 'D:\AG99live-training'
.\download_wheels.ps1 -Root 'D:\AG99live-training'
python .\check_assets.py --root 'D:\AG99live-training'
```

模型下载脚本固定了当前检查过的 Hugging Face revision，便于两次训练复现同一基础模型。
重新选择基础模型时，应同步修改 JSON 配置和下载脚本。

## 数据准备

录制和审阅完成后，使用当前 timed 候选数据生成统一切分。

```powershell
Set-Location 'C:\Users\Administrator\Documents\GitHub\AG99live\experiments\dual_architecture'
.\prepare_dataset.ps1 `
  -Candidates '..\data\timed\2026-11-21\candidates.jsonl' `
  -Manifest '..\data\timed\2026-11-21\manifest.jsonl' `
  -OutputDir 'data\architecture-comparison-v1'
```

后续录制产生新快照时，只替换 `-Candidates` 和 `-Manifest`。两个模型必须复用同一个
输出目录，不能分别重新随机切分。

## 云端环境和上传

在本机准备好模型、Linux wheels 和训练脚本后，可以使用已有的 AutoDL SSH 连接上传。
该脚本不会写入密码，SSH 会按本机密钥配置进行认证。

```powershell
Set-Location 'C:\Users\Administrator\Documents\GitHub\AG99live\experiments\dual_architecture'
.\sync_to_autodl.ps1 `
  -LocalRoot 'D:\AG99live-training' `
  -HostName 'connect.weste.seetacloud.com' `
  -Port 14475 `
  -UserName root `
  -RemoteRoot '/root/ag99live-training' `
  -ModelSet qwen
```

截图中的 50 GB 数据盘空间比较紧，建议先用 `-ModelSet qwen` 训练 Qwen，再清理 Qwen 基础模型和输出，换成 `-ModelSet rwkv` 上传第二个模型。也可以选择更大的数据盘后使用 `-ModelSet all`。数据录制完成后，脚本会把 `data\architecture-comparison-v1` 一并上传。

## 云端安装和训练

```bash
cd /root/ag99live-training/experiments/dual_architecture
bash setup_autodl.sh
bash run_train_qwen.sh
bash run_train_rwkv.sh
```

训练完成后，在同一份测试集上分别运行结构评估：

```bash
.venv/bin/python evaluate_sft.py \
  --config qwen3_5_9b_full.json \
  --max-samples 100 \
  --report output/qwen3.5-9b-full-v1/test_generation.json
```

将配置文件替换为 `rwkv7_2_9b_full.json` 后，报告字段保持一致，便于比较 JSON 合法率、动作协议通过率和人工复核样本。

两个训练脚本使用 BF16、梯度检查点和 8-bit AdamW。8-bit 优化器只压缩优化器状态，模型参数和梯度仍然进行全参数更新，因此这仍是全参数 SFT，不是 QLoRA。Qwen9B 在单张 84GB 卡上需要这个配置来控制优化器显存。

RWKV7 的全参数脚本是实验路径：它使用模型随附的 PyTorch runtime，不是官方推荐的高效微调入口。
脚本会传递 `attention_mask`、对支持的 runtime 启用 gradient checkpointing，并默认只对二维及以上
矩阵参数施加 weight decay；84GB 卡的默认配置是 batch 1、2048 token、梯度累积 16。官方社区更推荐
RWKV-PEFT 的 State Tuning 或 LoRA：State Tuning 使用 `--peft state --op fla`，LoRA 使用 CUDA operator，
两者都应配合 gradient checkpointing。若目标是研究循环状态能力，优先采用 State Tuning；不要把当前
全参数 runtime 脚本的 OOM 结果当成 RWKV 架构本身的显存结论。

当前脚本不会在数据不完整时自动补数据，也不会把两个模型的输出互相蒸馏。训练轮数和学习率只由各自配置控制，最终比较使用同一测试集和统一的动作协议检查。
