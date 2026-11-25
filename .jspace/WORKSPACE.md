# J-Space Workspace Ledger

## Goal
准备 Qwen3.5-9B 与 RWKV7-2.9B 的统一训练数据切分、全参数 SFT 入口、本机模型和依赖下载、以及 AutoDL SSH 上传脚本，数据录制完成前不启动训练

## Core
- 环境动作来源与生命周期 — 所有环境候选最终只通过 Director、ModelEngine 和参数混合器进入一次 Live2D 写入

## Verified
- ✓01 ambient director/scheduler/mixer boundaries are internally consistent — verified by: all three frontend typecheck targets passed, Vite production build passed, stale-symbol search covered frontend and docs
- ✓02 foreground plans no longer preempt interaction sway or ambient contributions — verified by: source review covered all relevant call sites in motionStart, useModelEngine and parametermixer

## Open
- ?01 真实 Electron/Live2D 视觉表现是否符合预期 — settled by: 目标模型启动后观察本地、素材和模型被动动作并检查对话期间参数混合日志

## Next
等待录制数据定稿后生成统一切分、上传最终数据并通知用户启动云服务器
