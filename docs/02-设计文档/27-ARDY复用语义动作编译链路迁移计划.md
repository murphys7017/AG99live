# ARDY 复用语义动作编译链路迁移计划

## 目标

将 ARDY 从独立的 Live2D 参数轨迹播放器迁移为动作素材来源。ARDY 继续生成并交付 Core27 骨骼窗口；Adapter 将其整理为当前 `engine.motion_intent.v4` 语义动作步骤；随后统一交给 `MotionPlanService`、当前 Semantic Axis Profile、`engine.parameter_plan.v3` 和现有桌面参数播放器。

本次不修改 Mk6 Profile、参数绑定或现有动作编译器的语义。`legacy` 模式继续使用现有输入与编译路径。ARDY 模式只替换动作来源，不拥有另一套 Live2D 参数播放路径。

## 迁移前现状

- ARDY 服务固定输出 40 帧、20 FPS 的 Core27 窗口。这是模型服务输入契约，本次保留。
- `runtime/ardy_dialogue.py` 迁移前将身体结果编译成独立 `engine.body_motion_track.v1`，并通过 `output.segment.ardy_body` 交给 Electron。
- Electron 的 `body_motion_track.ts` 与 `ActiveParameterRuntime.collectBodyMotionContributions` 构成另一套直接写 Live2D 参数的播放路径。
- 面部动作使用 `compile_ardy_face` 单独筛 Profile、创建新的 `MotionPlanService` 并编译；身体动作没有进入该编译器。
- 普通语义动作已经支持由 `assistant_text` 和实际 TTS 音频时长确定目标时长，并输出 `engine.parameter_plan.v3`。

## 当前进度

- 已新增 ARDY → `motion_intent.v4` 语义动作构造器；头身角度保持语义轴值，由当前 Profile 的 strong range 归一化，不直接生成 Live2D 参数值。
- ARDY 表情步骤与身体语义轴合入同一份 intent；正式段落由标准 `compile_motion_slot` 和 `MotionPlanService` 编译。
- `output.segment` 不再发布 `ardy_body`；Provider bridge 和 protocol builder 中对应出口已删除。
- 有实际音频时优先使用 TTS 音频时长；没有音频时，ARDY 段按文本字符、英文词和标点估算目标时长。
- Electron 的旧 ARDY 身体预览执行器仍保留给 Motion Lab 手动诊断；正式对话不再调用它。Profile、旧模式输入和旧模式编译逻辑均未改动。
- 正式对话专属的 `ardy_body` 接收、会话状态和时间轴播放代码已清理；Motion Lab 的手动预览仍使用独立身体轨迹接口。
- 代码审阅和静态检查已完成。ARDY / legacy 两种模式的实机效果与同步仍由用户验收。

## 目标链路

```text
ARDY Core27 固定窗口 ─┐
                      ├─ Adapter 动作整理 → engine.motion_intent.v4
ARDY 表情步骤 ────────┘                         ↓
                                  现有 MotionPlanService
                                  当前 Semantic Axis Profile
                                  engine.parameter_plan.v3
                                             ↓
                                  现有桌面参数播放器
```

## 参数混合边界

ARDY 的正式对话链路在 Adapter 侧的最后输出是 `engine.motion_intent.v4`；随后它和其他动作来源一样进入 `MotionPlanService`，得到 `engine.parameter_plan.v3`。桌面端不接收 ARDY Core27、ARDY 身体轨迹或 ARDY 专属播放命令来驱动正式对话。

进入 Live2D runtime 后，参数计划、语音口型、呼吸、表情、交互和其他活动来源都只产生参数贡献。`ActiveParameterMixer` 负责在单帧内解析这些贡献，`commitParameterFrame()` 是写入 Cubism Core 的唯一提交点；任何 ARDY 或预览输入都不得绕过这个边界直接写 Core。Motion Lab 的 `engine.body_motion_track.v1` 也只是诊断预览贡献，不能改变正式 ARDY 链路。

## 实施步骤

1. **建立语义动作适配器**
   - 输入已验证的 Core27 窗口、ARDY 面部步骤和 Persona tendency。
   - 从现有 `normalize_ardy_chunk` 提取头部相对躯干、躯干整体和分段脊柱特征。
   - 将动作特征按 Profile 的 neutral / strong range 归一化为语义轴值，不直接写模型参数值、不修改 Profile。
   - 与面部步骤按相对时间合并；步骤数、时长和轴值遵守 `motion_intent.v4` 现有校验。
   - 生成供标准编译器使用的语义轴时间序列；不把 Core27 或 ARDY 专属轨迹送入桌面播放协议。

2. **接入现有编译与定时**
   - ARDY 与 legacy 两种模式最终都通过 `OutputSegmentCoordinator.compile_motion_slot` 调用同一个 `MotionPlanService`。
   - 没有音频时按中文字符、英文词数和标点停顿估算时长；有 TTS 时使用实际音频时长覆盖估算值。
   - 由现有编译器完成时长缩放、Profile binding、平滑和参数计划生成。
   - ARDY 40 帧只作为输入采样，不再把 2 秒作为最终播放时长。

3. **移除 ARDY 专属 Live2D 播放链路**
   - 已删除 `output.segment.ardy_body` 的生产对话传递；继续清理仅由正式对话遗留状态支持的桌面代码。
   - 保留 Motion Lab 的手动轨迹预览作为诊断工具；它不参与正式对话播放。
   - 删除仅供 ARDY 面部单独编译的实现，将其能力并入统一语义意图构造与标准编译入口。

4. **保证旧链路隔离**
   - `legacy` 模式不发 ARDY 请求，不改变现有动作意图内容、编译调用参数和播放协议。
   - 在编排层按模式选择输入来源，模式选择之后只保留一个编译入口。
   - 不混合 legacy 与 ARDY 的身体动作，也不允许两种来源同时写同一段参数计划。
   - 不修改 Profile、Profile schema、参数混合器优先级或桌面时间轴实现。

5. **审阅与验证**
   - 检查新旧模式的完整调用链、取消和失败收口、无身体动作时的面部动作行为、TTS 缺失行为。
   - 用真实 Profile 核对生成的语义轴均存在且可写，动作步骤满足现有协议边界。
   - 已运行受影响模块的 Python 3.12 编译、Ruff 检查、前端类型检查和 diff whitespace 检查。
   - 尚未运行完整集成测试或 ARDY 服务、TTS、Mk6 的实机验收；这些由用户完成。
   - 由用户实测 Mk6 动作观感、方向、幅度、语音同步和 legacy 无回归。

## 不变量

- 不改 Mk6 Profile 或其参数 binding。
- 不改 ARDY 服务的 Core27 40 帧 / 20 FPS 协议。
- Electron 只接收标准参数计划，不接收 ARDY 骨骼或 ARDY 专属身体轨迹。
- 面部与身体动作在同一语义动作计划中编译，使用同一段音频目标时长。
- 旧模式仍可独立使用；ARDY 失败不能静默回退并产生第二份动作。

## 完成标准

- ARDY 正式对话不再发布或播放 `ardy_body` / `engine.body_motion_track.v1`。
- ARDY 面部和身体语义轴共同进入一个 `engine.motion_intent.v4` 编译请求。
- 统一输出 `engine.parameter_plan.v3`，时长匹配该段 TTS 时长。
- legacy 模式代码路径与原行为保持一致，工作区审阅确认没有误改 Profile。
