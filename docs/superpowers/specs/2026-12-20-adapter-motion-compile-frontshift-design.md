# TS 前端计算迁移到 Python Adapter 实施规格

- 编写日期：2026-12-16
- 状态：代码迁移阶段已完成；Python Adapter 负责音频特征、动作编译、素材组合和环境候选调度，TypeScript 桌面端负责播放时钟、动作执行、参数混合和 Live2D 渲染。当前剩余工作是迁移行为核对、目标桌面的嘴型/流式验收与资源测量
- 目标执行者：6.2 SOL
- 范围：把音频特征分析、动作素材组合和语义动作编译迁入 Python Adapter；桌面端保留 UI、播放时钟、动作执行和 Live2D 渲染
- 基线：当前 Adapter `protocol/schema_manifest.json`、当前 Electron/TypeScript 调用链

## 1. 执行摘要

本次迁移分成三个相互关联的工作流：

1. **语音输出特征**：Adapter 用 CPU DSP 分析 TTS 音频，迁移并统一当前 TypeScript 的波形、频谱、能量、重音和口型特征计算，生成按音频时间定位的特征。Electron 只按现有播放时钟读取特征并应用到 Live2D。
2. **动作素材组合**：把素材配方选择后的片段/参数原子组合、`.motion3.json` 曲线读取与采样迁入 Adapter。
3. **语义动作编译**：把 `engine.motion_intent.v4`、语音动作请求和素材动作编译成现有 `engine.parameter_plan.v3` 的逻辑迁入 Adapter。所有生产者必须在发送前得到参数计划。

迁移完成后，TypeScript 不再包含音频分析算法、素材组合器或参数计划编译器。它仍解析并校验 Adapter 发来的计划，管理真实播放时间线，执行计划、融合参数并调用 Cubism。

本次不以“代码搬到 Python”作为性能结论。它应降低 Electron 渲染进程的计算负担；总 CPU、内存、端到端延迟和嘴型质量必须通过目标电脑上的实测确认。音频分析先使用 CPU DSP，不引入神经网络或 CUDA 推理；只有后续需求明确要求提高音素级口型质量时，才另行评估模型方案。

## 1.1 当前进度快照

当前仓库 HEAD 为 `2b020e46`。迁移相关代码基线仍包含 `18c4d6b4` 的音频分析队列容量修复；后续桌面动作记录快照修复和 Web 控制页状态拆分没有改变 Adapter/桌面协议。当前工作区继续拆分了 Web Motion Lab 与 Profile/样本状态，并重建了 AstrBot 实际加载的控制页 bundle。源码更新本身不能证明 AstrBot 插件已重载或 Electron 进程已更新；现场测试应先确认 Adapter 与桌面端确实运行匹配构建。磁盘配置选择 `Mk6_1.0`，但运行进程加载状态仍需在目标机器确认。源码实现状态与桌面实测状态必须分开记录。

| 工作流 | 当前实现 | 验收状态 |
| --- | --- | --- |
| 音频特征生产 | Adapter `AudioAnalysisRuntime` 已接入缓存 WAV 与 OLV PCM，输出 `ag99.audio_features.v1`；现在记录首批/总帧数及口型强度范围 | 先前桌面日志显示特征流中途进入 non-ready 终态；旧队列容量小于 PCM credit window，`18c4d6b4` 已对齐容量。远端重载后的复测仍待完成 |
| Live2D 消费 | `lipSyncTimelineSink` 按 Turn/Segment 身份采样；`SpeechSignalRuntime`、`ActiveParameterRuntime` 和 `ActiveParameterMixer` 记录采样摘要与实际口型参数贡献 | 旧日志确认有口型参数帧提交，但一个约 5.84 秒的段仅采到 31 帧、缺失 319 帧；队列修复后的完整采样与视觉效果尚未复核 |
| TypeScript 音频分析 | 当前 `frontend/src` 未发现 `AnalyserNode`、FFT/RMS 或口型特征推导实现；桌面链路消费 Adapter 特征 | 已从当前生产路径移出；Phase 6 不得重复删除不存在的分析器 |
| Adapter MotionPlanService | 已支持单姿态、weighted/timed sequence、关系约束、性能预算、语音姿态和素材组合；普通段、OLV、Pre-action、speech-only 与 preview 已调用 | 生产路径唯一由 Python 编译；与旧 TS 实现的完整行为等价尚未通过固定样本或实测建立，不把静态接线当作 parity 证据 |
| 普通段与延迟动作 | `OutputSegmentCoordinator` 在发布前编译 motion slot；晚到结果保留原段身份并使用已缓存音频时长或从缓存文件读取时长 | 生产编译已接通；迟到、TTS 失败和时序边界仍须在真实输出链验收 |
| OLV 累计动作 | `IncrementalOutputSession` 在 revision 发送前调用 Adapter compiler；桌面只追加校验后的计划前缀。空且已完成的 motion stream 可单次请求 speech-only plan | Python 生产路径和 fallback 协议已接通；真实流式音频/动作同步仍待验收 |
| Pre-action | Python `PreActionRuntime` 生成、校验 intent，通过 `MotionPlanService` 编译并发送 `olv.pre_action.v2` 参数计划 | Electron 校验计划与 Profile 身份、有效期后直接交给既有参数执行器；不再本地编译 |
| 环境与素材动作 | Adapter `AmbientMotionScheduler`、`MaterialMotionComposer` 和 MotionPlanService 负责候选调度、曲线组合及编译；`OutputSegmentCoordinator` 处理回复段素材动作 | 生产链已改用 `output.ambient_action`；桌面 `AmbientActionDirector` 仍负责实时准入、释放和终态反馈 |
| 环境动作执行 | 没有独立的 `output.idle_motion` wire；Adapter 发送 `output.ambient_action`，Electron `AmbientActionDirector` 做实时准入、释放并调用现有参数计划执行器 | Adapter 编译与桌面执行职责已分开；`idle_motion` 仅作为内部动作来源/owner 名称 |
| Web Motion Lab | 浏览器提交 raw intent/轴编辑值到 Adapter preview API；Adapter 编译或校验保存的 parameter plan 后发送桌面预览 | 源码和刚重建的控制页 bundle 均使用 raw-intent -> Adapter -> parameter-plan 路径；SSE 生命周期、预览和实例身份状态已从页面装配层拆入 `useWebMotionLab`，Profile/样本请求拆入 `useWebMotionTuning`；真实桌面加载与播放仍待验收 |
| Electron / bridge 预览 | `previewMotionIntent()` 只允许已由 Adapter 编译的动作资源；`previewRecordedParameterPlan()` 校验身份后重放计划 | Electron 不再编译 raw semantic intent 或历史 compiled semantic DTO |
| 桌面动作记录快照 | DesktopBridge 对 `motionPlaybackRecords` 做严格联合类型克隆 | 已补齐 `parameter_plan` 记录分支，避免有效记录被按未知 payload 丢弃；此问题影响记录快照，不是实时动作播放或嘴型中断原因 |
| 版本与运行证据 | Python 3.12 compileall、protocol manifest、完整 TypeScript typecheck、Adapter 控制页生产构建和 `git diff --check` 已通过；协议边界烟测接受合法上下文、拒绝旧 revision/未知字段。构建产物提交 raw `engine.motion_intent.v4`，不含旧 `compiled_semantic_motion` 编译输入 | 静态检查不覆盖真实 AstrBot、TTS、OLV、模型参数和嘴型观感 |
| Mk6 模型口型声明 | Mk6 的 `.model3.json` 将 `ParamMouthOpenY` 放在 `LipSync` 组；Physics 将其作为输入驱动 `PhyMouth1/2` | 源码与 AstrBot 部署目录声明一致，磁盘配置选择 `Mk6_1.0`；运行进程加载状态和桌面观感尚未验收 |

### 当前嘴型故障判断

已有桌面日志把故障缩小到音频特征流。一个约 5.84 秒的 segment 记录了 `sampleCount=31`、`missingFrameCount=319`；同一段在 `featureSeq=27` 还有一条被接受的特征事件。当前 `useTurnPlaybackSessionStore` 只对首批或非 `ready` 状态记录这类事件，因此 `featureSeq=27` 是非 ready 终态，不是普通特征批次。另一段在首批等待处明确记录 `status=unavailable`。桌面因此会清空该段已缓存特征，后续播放时没有可采样帧。

这组旧日志同时出现 `lipSyncContributionCount=1` 的参数提交，说明口型消费路径至少曾提交过信号；不能把故障简单归结为模型没有口型参数。现有浏览器导出折叠了 payload 字段，缺少 Adapter 的 `Audio analysis unavailable` 原因，因而无法仅凭附件确认终态的具体 reason。

源码对照发现，旧 Adapter 分析队列容量为 8，而 OLV PCM credit window 允许 64 个 frame；队列满会终止分析并发布 unavailable。提交 `18c4d6b4` 将队列容量对齐至 `WINDOW_FRAMES`，并为 terminal marker 增加一个槽位，且增加了完整 credit window 的输入验证。附件日志早于该提交，现象与队列溢出路径吻合；因此队列溢出是当前最可能根因，但修复效果仍须在部署并重载新版本后现场确认。

首批特征等待边界已经修正：Electron 在首批 PCM 预缓冲后最多等待 120 ms；超时只释放音频起播，不把当前特征轨标为 unavailable，后续仍可接收并采样迟到特征。缓存 WAV 由 Adapter 启动后台分析后立即发布输出段，分析完成后继续发送特征。两种路径仍需分别验证，不能把等待超时推断成所有 TTS 都会闭嘴。

Mk6 源码与 AstrBot 部署目录中的模型都声明 `ParamMouthOpenY`，当前磁盘配置也选择 `Mk6_1.0`。静态配置正确仍不能证明运行进程已加载它，也不能证明嘴型参数在真实播放时发生变化。

### 嘴型诊断顺序

1. 确认测试客户端与 Adapter 来自当前源码构建，记录实际模型和使用的是完整 WAV 还是 OLV；用一条短 TTS 固定 `turn_id`、`message_id`、`sequence` 和 `stream_id`。
2. 检查 Adapter 是否对该身份发出 `ready` 特征，首批/总帧数、时间范围、`lip_sync_intensity` 最小值和最大值；日志只记录摘要，不记录 PCM 或完整特征正文。
3. 检查 Electron 是否接受同身份特征，是否发生 `audio feature batch rejected`、首批等待超时或 unavailable；检查 `speech-audio:<turn_id>:<message_id>:<serial>` 的采样数量、强度范围和实际参数贡献。
4. 检查实际加载模型的 LipSync 参数 ID、参数范围和 `_lipsync` 状态；对比 Mixer 解析值、Physics/Pose 后的帧暂存值和提交到 Cubism 的值。
5. 按首个失败边界修复；不得把静态配置检查当作用户现场问题已解决，也不得先盲目放大嘴型系数。
6. 同一模型分别验收完整 TTS 和 OLV：嘴型确实开合、与音频同步；打断后特征和口型状态清理；无口型参数模型仍能正常播放。

诊断结果应使用同一段身份串起 Adapter、Electron track、播放采样与 Cubism 参数记录。若问题依赖桌面现场信息，保留 Phase 1 为未验收状态，不把未验证假设写成根因；Phase 2 静态迁移可以继续。

## 1.2 C++ 与当前迁移的边界

- C++ Native Runtime 是旧版实现；其协议和运行时行为不是当前 TS/Adapter 的规范。
- 本计划只覆盖 Python Adapter 与 TypeScript/Electron。TS/Adapter 开发无需维护旧 C++ 协议兼容、双轨路径或 TS/C++ 行为一致性，也不以 C++ 构建、CTest 或 Native 实机结果作为本计划门槛。
- 当前有效契约以 Adapter `protocol/schema_manifest.json`、生成的 TypeScript 类型和实际生产调用链为准。TypeScript 与 Python 之间的行为迁移仍需核对；这和 C++ 无关。
- 未来若进入 C++ 发布实现，应在 TS/Adapter 契约稳定后另立计划，从当前契约重新设计 Native runtime；只把 Cubism/D3D11 等底层视为候选资产，逐项检查耦合后再决定复用。

## 2. 迁移边界

| 功能 | 迁移到 Python Adapter | 桌面端保留 |
| --- | --- | --- |
| TTS 音频分析 | CPU DSP、逐帧口型/声学特征、语音能量与重音、语音信号整形 | 从播放时钟按 `t_ms` 采样和插值；把值交给参数混合器 |
| 动作素材 | 配方、片段和参数原子选择；动作曲线读取、求值和采样；构造素材动作意图 | 收到参数计划后做实时准入、释放和混合 |
| 语义动作 | 意图校验、Profile 绑定、关系图、强度、时序、节奏、性能预算、参数轨迹和最终计划校验 | 校验计划与本机模型/Profile 身份；依播放时钟执行 |
| 环境动作策略 | 迁移当前 `AmbientActionScheduler` 的计时、冷却、候选选择和素材配方选择到现有 Feature Runtime | 保留 `AmbientActionDirector` 的最后准入、实时释放、混合和终态反馈 |
| UI 与运行时 | Web 面板只提交原始配置/意图并展示结果 | Electron/Web UI、用户交互、状态展示 |
| 音频输出 | 不迁移 | HTMLAudio/WebAudio、PCM 播放、音频设备和播放时钟 |
| 模型执行 | 不迁移 | `ActiveParameterMixer`、Cubism 参数写入、Physics/Pose/Expression/眨眼和绘制 |
| 播放生命周期 | 不迁移 | Turn/Segment/Playback 身份、队列、打断、暂停、恢复、结束与唯一 `playback_finished` |

不要把 WebAudio `AnalyserNode`、动画帧循环、活动播放计划或 Cubism 对象传给 Adapter。不要让 Adapter 判断音频已播放、动作已执行或 Turn 已结束。

## 3. 当前实现事实

### 3.1 音频链路

- 完整音频在 Adapter 的 `runtime/output_segment_coordinator.py::_flush_segment` 处理。`MediaService.cache_audio_file()` 返回规范化后的缓存文件路径和播放 URL；分析应读取这个实际缓存文件，避免再次解码原始临时文件。
- OLV PCM 在 `runtime/incremental_output.py::IncrementalOutputSession.append_audio` 进入 Adapter，格式为 32 kHz、单声道、PCM16LE。音频通过现有二进制帧发送，不是 Base64。
- Adapter `services/audio_analysis/runtime.py` 与 `dsp.py` 已处理缓存 WAV 和 OLV PCM，并以音频时间戳发送 `output.audio_features`；分析故障只应让该段特征不可用，不应中断音频。
- Electron `turn-playback/audioFeatureTrack.ts` 按 Turn/Segment、sequence 和 stream 身份接收并采样特征；`lipSyncTimelineSink.ts` 与 `SpeechSignalRuntime` 消费这些特征，参数混合和 Cubism 写入仍留在桌面。
- 当前源码已没有旧的 `AnalyserNode`、FFT/RMS 口型分析路径。`speechsignalruntime.ts` 当前负责采样 Adapter 特征，不再负责语音信号推导。
- OLV 的 `pcmTimelinePlayback.ts` 对首批特征等待 120 ms；超时只允许音频继续起播，track 保持 pending/ready 生命周期，后续迟到帧仍可恢复并驱动当前播放段。缓存 WAV 由 Adapter 启动后台分析后立即发布输出段，不再同步等待首批特征。首批等待是否仍影响实际口型，需要纳入现场诊断。
- `speechOutputRuntime.ts` 建立音频输出图；`conversationPlaybackAudioRuntime.ts` 将音频与 lip-sync 时间线连接。它们拥有桌面播放职责，不是分析服务。

### 3.2 迁移前动作链路基线

以下是迁移前 TS 编译/组合调用点快照，用于审计生产入口是否都已切换；其中列出的 compiler、composer 和 scheduler 路径不是当前生产实现，不应作为待删除文件清单。

| TS 定义 | 真实上游调用与下游 | 迁移判断 |
| --- | --- | --- |
| `compiler/compileParameterMotionIntent.ts` | `runtime/motionStart.ts::prepareCompilableMotionPayload()`；由普通段、延迟动作、Pre-action、speech-only 和桌面 raw preview 进入 | 统一参数计划编译入口；这些生产来源改由 Adapter 生成计划后，删除此 compiler 调用 |
| 同上 | `useModelEngine.ts::startIdleMotion()` 在本地 ambient 候选没有预编译计划时调用 | 本地 idle 生产动作；候选与计划生成迁 Adapter，Electron 只保留准入、播放和释放 |
| 同上 | `runtime/watchStreamedExpression.ts::watchStreamedExpression()` 对每个 OLV 累计 prefix 调用 | OLV 生产 revision；改消费 Adapter 发来的完整 parameter plan revision，再保留只追加前缀和本地 timeline 检查 |
| 同上 | `composer/materialMotionPlan.ts::compileMaterialMotionPlan()` | 素材动作计划编译；迁到 Adapter material composer + MotionPlanService |
| `compiler/compileModelParameterPlan.ts` | `compileParameterMotionIntent()` 与 `useModelEngine.ts::previewCompiledSemanticMotion()` | 前者随 compiler 迁移；后者是 Electron 对旧 `compiled_semantic_motion` DTO 的重编译入口，编辑预览改发 raw DTO |
| `composer/materialMotionComposer.ts::composeMaterialMotion()` | `composer/materialMotionAction.ts::prepareMaterialMotionAction()`；上游是 `ambientActionScheduler.ts::createMaterialCandidate()` 与 `useModelEngine.ts::prepareInteractionMaterialRecipe()` | recipe 到参数动作的生产组合迁 Adapter；历史 sample 的只读展示保留 |
| `composer/motionMaterialCurve.ts::loadMaterialMotionCurves()` | `composer/materialMotionPlan.ts::compileMaterialMotionPlan()` 读取注册 `.motion3.json` 曲线并生成参数 keyframes | 迁 Adapter；使用其已扫描模型目录，不从 Electron HTTP 回读 |
| `speechOnlyMotion.ts::buildSpeechOnlyCompilerIntent()` | `useModelEngine.ts::preparePlaybackTimeline()` 和 `onPlaybackTimelineStarted()`；最终进入 `motionStart.ts` | 完整 WAV 的无动作 speech-only 由 Adapter 随段编译；OLV 只保留一次 request/result 身份与本地时间线 admission，不保留 TS intent 构造/compiler |
| `useModelEngine.ts::previewMotionIntent()` | `app/usePetDesktopRuntime.ts` 的 `system.motion_preview` handler | 保留模型身份复核、播放器准入与执行；raw semantic compiler 从桌面删除 |
| `useModelEngine.ts::previewCompiledSemanticMotion()` | Web Motion Lab / desktop bridge 的 `preview_compiled_semantic_motion` command | 当前 UI 编辑历史 compiled DTO 后在桌面再次编译；改由 Web 提交 raw 轴/step DTO 给 Adapter，plan 回桌面直接执行 |
| `useModelEngine.ts::previewRecordedParameterPlan()` | desktop bridge `preview_recorded_parameter_plan` 与 Web Motion Lab 记录动作重播 | 仅历史 plan 的结构/Profile 校验和播放准入，保留；不属于生产编译器 |
| `compiler/compiledSemanticMotionParser.ts::cloneCompiledSemanticMotion()` | Motion Lab/训练样例存储、runtime snapshot、历史显示和旧样例校验 | 这是被多处历史/诊断路径使用的只读 DTO clone/validation；迁移完成后移到 types/diagnostics 模块，不当作无生产调用代码删除 |

- `compileParameterMotionIntent()` 当前 stage 顺序包括 intent validation、axis resolution、intensity、semantic relation graph、mode/timing、performance governor、performance schedule、speech pose、parameter binding、parameter track graph 和 resource policy。迁移必须按 §6.1 覆盖；只把 `motion_steps` 转换成静态 targets 会改变语音跟随、关键帧和时序语义，不能作为完成。
- Adapter 已在 `live2d/scanner/scan.py`、`motion/material_catalog.py` 和 `runtime/state.py` 持有 Profile 与 material catalog。迁移不再要求把生产编译输入同步给 TS；Profile Editor/展示仍需的只读摘要，应按真实 UI 读取确定后再精简。
- `motion_resource_id` 与 parameter plan 是不同执行形态。语义 compiler 迁移必须保留完整 Live2D motion resource 校验/播放路径，不把资源 ID 降格成 parameter plan，也不允许 Electron compiler 接回普通 `motion_steps`。
- 参数计划最终由桌面端执行。`mergeContinuityHandoff` 使用实际在播计划；PlaybackTimeline、队列、过期拒绝、打断、释放和 Cubism 写入均由 Electron 保留。

### 3.3 必须保留的运行时输入

迁移不得把以下输入默默置空：

- 编译所需的 Profile、模型、动作目录、配置和 `motion_engine_intensity_scale` 必须来自 Adapter 当前生效快照；每个计划都带上 `model_id`、`profile_id` 和 `profile_revision`。
- `performanceGovernor` 使用上一个已启动计划的方向做重复方向衰减。桌面端应在参数计划真正启动/替换时发送有身份的轻量 `motion_runtime_context` 更新；Adapter 只把它当下一次编译输入，不拥有动作生命周期。
- 现有 `PerformanceCurveCoordinator.attach_ready_hint()` 必须保留在编译前：先把匹配的 curve hint 附到原始 intent，再调用 MotionPlanService。curve consumed/skipped/failed 观测也由 Adapter 在编译结果确定后提交；不能把 hint 附到 parameter plan 后假设它仍会参与编译。
- Adapter 编译只使用 Adapter 已知的段时长、输入意图和配置快照，不查询桌面实时播放时间，也不请求“剩余时长”。完整音频使用缓存文件时长；OLV 使用当前已知时长或动作自身有界时长，并以 `segment_start` 为锚点。桌面收到晚到计划后用本地 PlaybackTimeline 判断是否仍可执行，过期就拒绝动作并保留音频。不得新增播放时钟、周期状态上报或普通动作编译往返查询。
- 桌面端的 `mergeContinuityHandoff` 继续使用真实当前计划补齐释放参数，不能迁到 Adapter 的静态编译上下文里。
- Adapter AudioAnalysisRuntime 按音频段 sequence 串行维护语音信号整形状态，保留相邻连续段间 posture phase 与包络连续性；Turn 被打断、段序断裂、桌面断连或分析器重置时清空该语音状态。该状态不参与动作计划执行和播放终态。

在 phase 0 用源码追踪和一条完整/一条延迟动作调用链确认 Adapter 已有的时长、段文本、speech cue 和配置输入。不得以 `continuityEnvelope = null` 或固定默认时长绕开可用数据；也不得把实时播放时钟传给 Adapter。

## 4. 目标数据流

```text
TTS 完整音频文件 ─┐
                  ├─> Adapter AudioAnalysisRuntime + CPU DSP
OLV 32k PCM ──────┘       └─> output.audio_features（按音频时间戳的特征）
                                     └─> Desktop 按本地 PlaybackClock 采样
                                           └─> SpeechFeatureTrackRuntime
                                                 └─> ActiveParameterMixer / Cubism

Provider motion intent ───────────────┐
Ambient Feature / 素材配方 ───────────┤
Pre-action / idle motion ────────────┼─> Adapter MotionPlanService
Web Motion Lab / tuning preview ──────┘       ├─ Profile + settings + curves
                                               └─ engine.parameter_plan.v3
                                                     └─ Desktop validate / schedule / mix / render
```

Audio feature track 和 parameter plan 都是无播放副作用的数据。Adapter 可以生产和发送数据；桌面端仍是播放与 Live2D 状态的唯一执行者。

## 5. 音频分析迁移规格

### 5.1 DSP 职责与实现边界

当前 TS 实现是确定性 DSP，不是机器学习模型。本次把这条现有算法链迁到 Adapter，并让 Python 统一生产桌面所需的逐帧音频特征；不新增神经网络、模型下载、远程推理或 GPU 推理依赖。

分析器输入为单声道 PCM、实际采样率、音频样本偏移和段身份；输出为按 30 Hz 网格标记的口型开合/圆唇/展唇、语音能量、重音及语音姿态特征。尽量复现当前 `lipSyncTimelineSink.ts` 与 `speechsignalruntime.ts` 的计算和状态连续性；文件音频与 OLV 分块必须使用同一套计算，不按处理完成时间给帧打时间戳。

音频分析只在 Adapter CPU 执行；可复用现有 `numpy` 做 FFT 和向量化计算，不添加 PyTorch、CUDA 或 ONNX GPU runtime。不要建立模型适配器、模型注册中心或通用推理框架。CPU DSP 不是质量升级承诺；它的迁移验收要以当前 TS 输出和真实 Live2D 观感为基线。

CPU DSP 必须满足以下目标电脑验收门槛：

- 覆盖完整缓存音频和 32 kHz PCM16LE OLV 分块；分块计算有界，不复制多份整段波形。
- 持续流 real-time factor 的 p95 不高于 0.75，特征队列不积累超过 500 ms；第一批可用特征在音频播放起点前最多等待 120 ms。分析不得持有共享 Turn/audio 锁或延迟 AudioCredit。
- Adapter 分析路径不调用 CUDA；在 1050 Ti 向量化服务继续运行时记录 GPU 显存基线与并行峰值，确认音频分析没有带来显存增量。
- 与当前 TS 基线比较时，嘴型同步误差 p95 不超过一帧（约 33 ms），嘴型观感不得明显退化。同步和质量要用目标 Live2D 模型人工复核，数值 smoke test 不可替代观感验收。

未通过这些门槛时，先定位 CPU、排队、时间戳或算法差异并报告；不得自动改用神经网络，也不得把浏览器算法作为长期生产回退。

### 5.2 Adapter 实现位置与生命周期

新增最小实现：

- `astrbot_plugin_ag99live_adapter/services/audio_analysis/contracts.py`：PCM 输入、特征帧和失败状态。
- `services/audio_analysis/dsp.py`：唯一的 CPU DSP 实现；复用已安装的 `numpy`，实现当前波形/频谱特征和对应的确定性后处理。
- `services/audio_analysis/runtime.py`：文件/PCM 接入、分块、时间戳映射、有界队列、取消和段身份清理。
- `protocol/audio_features.py`：出站特征载荷构造和边界校验。

DSP 处理任务随现有插件/平台生命周期创建并关闭；需要跨帧的整形状态以 `(turn_id, message_id, sequence, stream_id)` 隔离。中断、断连或 Turn 终态时取消对应任务并清理状态、释放缓冲区。不要在全局永久缓存波形或特征轨迹。

### 5.3 两种音频入口

**完整文件音频**

1. `_flush_segment` 调用 `cache_audio_file` 得到 `cached_path` 和 `audio_url`。
2. 缓存完成后，将 `cached_path` 交给 AudioAnalysisRuntime；按块读取 WAV/PCM，不一次性复制整段到多份内存。
3. 启动后台分析后立即发布音频段；后续特征在音频播放期间继续生成并发送。DSP 处理不阻塞共享 Turn 锁。
4. Adapter 不因首批特征迟到而取消分析流或标记本段不可用；音频正常发布，迟到特征仍可在播放期间回补。
5. 文件剩余特征以有界批次发送，消息顺序和 `t_ms` 单调递增。

**OLV PCM**

1. 在 `IncrementalOutputSession.append_audio` 收到原始 PCM bytes 后，把不可变块及 `sample_offset` 非阻塞提交给 AudioAnalysisRuntime。
2. 现有 `output.audio_stream_*` 二进制帧仍按现状发送；不要 Base64 编码 PCM，也不要等待 DSP 分析后才发送音频。
3. 分析任务不得持有 `_audio_lock`/共享 `_lock`，不得占用/延迟 AudioCredit。用有界队列；满载时丢弃后续分析特征并标记本段 lip-sync 不可用，音频和文本照常完成。
4. 桌面复用现有 PCM 起播预缓冲：音频达到原有预缓冲条件后，最多再等 120 ms 获取首批特征；超时就正常起播，但不让特征轨进入永久 unavailable 状态，迟到特征仍可在播放期间接收和采样。
5. Desktop 只采纳身份匹配、时间戳递增且未过期的 feature batches；迟到批次不重播、不倒退播放时钟。

### 5.4 音频特征协议

新增 `output.audio_features`，payload schema `ag99.audio_features.v1`，在 Adapter manifest 和 TypeScript 解析器登记。每个批次包含：

```json
{
  "schema_version": "ag99.audio_features.v1",
  "sequence": 0,
  "stream_id": "audio-feature-stream-id",
  "feature_seq": 0,
  "frame_hop_ms": 33.333333,
  "status": "ready",
  "final": false,
  "frames": [
    {
      "frame_index": 0,
      "t_ms": 0,
      "voiced": true,
      "speech_energy": 0.0,
      "speech_emphasis": 0.0,
      "lip_sync_intensity": 0.0,
      "mouth_round": 0.0,
      "mouth_wide": 0.0,
      "speech_head_gain": 0.0,
      "speech_body_gain": 0.0,
      "posture_phase": 0.0,
      "posture_strength": 0.0
    }
  ],
  "reason": ""
}
```

- 外层信封 `turn_id` 和 `message_id` 必须等于对应音频段身份；`sequence` 对应完整输出段顺序，OLV 使用 segment index。
- 完整文件可能在 `output.segment` 前发送起播特征。桌面按段身份维护有界、短 TTL 的 pre-segment feature inbox；段到达时合并，段终态/取消/断连时清除。不得因为 feature 先到就拒绝它，也不得无界保存未匹配身份。
- 一帧按 30 Hz 时间网格输出，`t_ms = frame_index * (1000 / 30)`；最后一帧可以短于一个完整 hop。所有信号归一化到 `[0,1]`，角度相位除外。
- 每批 `feature_seq` 从 0 连续递增；帧只追加，不允许同一时间戳静默改值。若模型依赖未来上下文，只发布已稳定帧。
- `status` 为 `ready`、`unavailable` 或 `failed`。分析失败只关闭本段嘴型/语音特征，不把 TTS、Turn 或完整音频标记失败。
- `speech.cues` 仍是 Adapter 已有的语义 cue，不与声学 feature track 合并。
- 特征是小型 JSON 数据；音频本体仍走现有 URL/PCM 二进制路径。不要把 PCM 放入 feature event。

### 5.5 TypeScript 改造边界

- 把 `lipSyncTimelineSink.ts` 的 `AnalyserNode`、FFT/RMS、`estimateVowelShape` 和 30 Hz `requestAnimationFrame` 分析循环删除。
- 把 `SpeechSignalRuntime` 改为只接收带 `t_ms` 的特征轨，并按现有 `PlaybackClockReader` 的段内 elapsed time 采样/插值。它不再做 voiced 判断、包络整形、重音检测或口型推断。
- 在 `PlaybackTimelineLipSyncSink` 的音频 attachment 上提供当前段内播放 elapsed time；复用当前 Audio/PCM 时间线，不创建独立时钟或定时器。
- Live2D 仍只从现有 `ActiveParameterRuntime` / `ActiveParameterMixer` 接收当帧信号。模型无口型参数时仅跳过嘴型参数；语音姿态和音频仍继续。
- 移除 `SpeechOutputRuntime` 中只为 lip-sync 分析创建的 `AnalyserNode` 图。音频输出、音量、AudioContext 唤醒、PCM playback graph 保持原有职责。
- Adapter 断开、停止、段结束或特征不可用时，桌面清空对应 feature track；音频时钟与终态照常运行。

## 6. 动作素材与编译迁移规格

### 6.1 Python 服务与职责

在现有 `astrbot_plugin_ag99live_adapter/motion/` 下增量扩展，不建第二套插件管理器或播放运行时：

| Python 模块 | 对应现有 TS | 主要职责 |
| --- | --- | --- |
| `motion/compiler/contracts.py` | `compiler/contracts.ts` | 输入/输出 DTO、上下文和失败码 |
| `motion/compiler/profile_context.py` | `profileIndex.ts`、`modelParameterCompileContext.ts`、`semanticParameterBinding.ts` | Profile 读取、身份校验、轴与参数绑定 |
| `motion/compiler/semantic_stages/` | `compiler/stages/*` | 意图校验、轴解析、强度、模式、关系图、参数绑定、资源和语音姿态 |
| `motion/compiler/timing.py` | `timingStage.ts`、`performanceSchedule.ts`、`performanceScheduleText.ts` | 时长、段落节奏、语义 cue 与 performance curve；先经现有 `PerformanceCurveCoordinator.attach_ready_hint()` 附加匹配 hint，再编译 |
| `motion/compiler/governor.py` | `performanceGovernor.ts` | 活动轴/步数预算、重复方向衰减和诊断 |
| `motion/compiler/parameter_tracks.py` | `parameterTrackGraphCompiler.ts`、`modelParameterBindingStage.ts` | 参数轨迹、关键帧和限制 |
| `motion/compiler/service.py` | `compileParameterMotionIntent.ts`、`compileModelParameterPlan.ts` | 统一入口，返回已校验的 `engine.parameter_plan.v3` |
| `motion/material_composer.py` | `materialMotionComposer.ts`、`materialMotionAction.ts` | Profile + recipe + catalog 组合成动作意图 |
| `motion/material_curves.py` | `motionMaterialCurve.ts`、`materialMotionPlan.ts` | 读取注册曲线、求值采样、写入计划关键帧 |

MotionPlanService 的执行顺序属于协议行为，按现有 TS stage 顺序迁移，不要按模块目录顺序自行重排：

1. 校验 intent schema、Profile/model/catalog 身份和输入范围。
2. 解析语义轴，应用 intensity scale 和 expression minimum，再应用 relation graph，最后解析 mode。
3. 解析 duration、speech cue、文字节奏和 performance curve；完整音频用 Adapter 已知文件时长，OLV 不等待最终总时长。
4. 使用最近一次桌面 `last_plan_axes` 提示执行 performance governor 的轴数/步数预算和重复方向衰减。
5. 建立 performance schedule，合成 speech pose modulation，按 Profile binding 映射到 Live2D 参数。
6. 构造 parameter track graph、关键帧与资源策略；仅产出有界的 `engine.parameter_plan.v3`，不在这里启动播放。
7. 对结果执行 §6.4 validator；失败返回稳定 stage/reason/diagnostics，不用默认 Profile 或静默删除坏轨迹。

先检查 `live2d/scanner/motion_scan.py` 及 scanner 的曲线解析，复用确实相同的 parser/Bezier 求值逻辑；不要复制一份不同的 motion 曲线解释器。曲线缓存限于 Adapter 进程，key 至少包含模型扫描源 hash、Profile revision 和资源相对路径，容量有上限。

`MotionPlanService` 只执行纯编译与素材组合，不创建 Turn、Segment、播放时钟、参数混合器或新的持久化配置。Profile、素材 catalog 和配置从 `runtime.StateStore` 当前权威状态读取。

### 6.2 当前生产入口与职责

| 入口 | 当前生产路径 | 迁移状态与剩余验收 |
| --- | --- | --- |
| 普通对话动作 | `OutputSegmentCoordinator` 在发送 `output.segment.v7` 前调用 MotionPlanService；桌面解析并按原 Segment 时间线执行 `engine.parameter_plan.v3` | 代码迁移完成；普通 TTS 和终态场景仍需桌面验收 |
| 延迟动作 | Adapter 在 `output.segment_motion` 发送前编译；桌面按原 Turn/Message 身份接收并用本地时间线拒绝过期动作 | 代码迁移完成；迟到、打断和断连场景待实测 |
| OLV | `IncrementalOutputSession` 编译每个累计前缀并发送 v2 parameter-plan revision；桌面只校验身份并追加前缀。无 plan 的已完成流最多请求一次 speech-only plan | 代码迁移完成；音频同步、迟到结果和清理待实测 |
| Pre-action | `PreActionRuntime` 校验 intent 并调用 MotionPlanService；桌面校验 Profile、request identity 和 expiry 后执行 | 代码迁移完成；Provider、取消和过期响应待实测 |
| 环境与素材动作 | Adapter Feature Runtime、AmbientMotionScheduler、MaterialMotionComposer 和 MotionPlanService 发送 `output.ambient_action`；桌面 `AmbientActionDirector` 经 `useModelEngine.startIdleMotion()` 将 plan 交给 `ActiveParameterRuntime` | 没有独立 `output.idle_motion` wire；`idle_motion` 只用于内部来源/owner 分类。准入、释放、模型/Profile 切换待实测 |
| Web Motion Lab 预览 | Web 发送 raw intent/轴编辑值至 Adapter preview API；Adapter 编译后通过 `system.motion_preview` 交给桌面 | 源码和仓库内构建产物均已确认使用 raw intent 与 parameter plan；仍需在 AstrBot 重载后验证桌面实际播放 |
| 调参样例 DTO | `motionTuningPayload` 与 Adapter tuning store 保存/校验 `compiled_semantic_motion`，供历史样例和诊断信息使用 | 保留数据读写与只读解析；不作为生产编译输入 |
| 记录计划预览 | `previewRecordedParameterPlan()` 接收 `engine.parameter_plan.v3`，校验模型/Profile 身份后调用现有播放器 | 不重新编译；预览事件来源标记为 `recorded_parameter_plan_preview` |
| Live2D Motion Resource | 已登记资源仍走 `resourceCatalog` 与原资源播放链 | 保持资源执行契约，不改成参数轨迹 |

Adapter 拥有候选生成、周期、冷却、素材组合与编译；桌面 `AmbientActionDirector` 只根据连接、模型、播放和交互状态准入或释放候选。桌面参数混合、实时执行和终态反馈继续由现有运行时拥有。

### 6.3 编译上下文与连续性

统一入口接受显式 context，至少包括：

```text
model_id, profile_id, profile_revision, catalog_source_hash
source, motion_source, assistant_text, speech_cues
target_duration_ms, speech_active, expression_intensity
settings_snapshot, continuity_hint, sampling_identity
```

- `sampling_identity` 用原有 `turn_id/message_id`；ambient、pre-action、preview 使用各自稳定 action/request id。
- 常规完整音频时长从 Adapter 已有音频文件元数据获取。OLV 已知时长可用时使用该值；流仍未结束时，按当前已知时长或动作自身有界时长编译，并保留 `segment_start` 锚点，不猜最终音频长度，也不请求桌面 elapsed time。
- `system.motion_runtime_context` 只携带桌面最近一次实际启动参数计划的紧凑连续性提示。Adapter 用递增 revision 拒绝旧更新，并用模型/Profile 身份决定是否可用于本次编译；协议不含时间戳或 TTL。它不是 playback ledger，不含音频时间线，也不能触发 playback terminal。
- 晚到的 OLV revision 仍按原段起点解释。桌面依据当前 PlaybackTimeline 决定是否可接纳；已超过动作有效窗口时拒绝该 revision 并保留音频流。禁止为每个 revision 新增 Adapter 到 Desktop 的同步查询。
- 每次编译捕获 settings/Profile/catalog 快照；异步期间若 revision 改变，丢弃旧结果并报告明确 reason。不能把新旧配置拼成一个计划。

### 6.4 编译结果及客户端职责

- 结果必须严格通过 Adapter 侧 `engine.parameter_plan.v3` 校验：Profile 身份、参数唯一性、范围、关键帧、动态限制和时长上限。
- 桌面收到计划后仍运行现有 `parseSemanticParameterPlan`，检查 schema、已加载模型和 Profile revision，然后交给已有 scheduler/player/mixer。
- 编译失败只影响动作槽，使用现有 motion failed/rejected 行为；不能使已成功的文本或音频失败。
- 编译结果可附上 diagnostics 与只读 `compiled_semantic_motion` 供 Motion Lab/训练样本展示；它是结果/诊断 DTO，不允许成为第二个客户端编译入口。
- Motion Lab 轴编辑值在浏览器映射为原始 `engine.motion_intent.v4.axis_values`/`motion_steps`，不能把编辑后的 `engine.compiled_semantic_motion.v1` 当作 compiler 输入。重放历史 parameter plan 是例外：它已是编译结果，只做严格 schema/Profile 校验后透传。

Python parameter plan validator 必须与桌面 `parseSemanticParameterPlan` 的接受边界一致，并补足 Adapter 出站边界：根对象和嵌套对象拒绝未知键；`model_id/profile_id/profile_revision` 匹配同一 Profile 快照；`duration_ms` 为 320–15000 的整数且等于 blend 三段之和；parameters 非空、parameter ID 唯一且数量不超过该 Profile 的绑定数；activation/keyframe 时间为有序整数并处于 duration 内；weight 在 `[0,1]`；dynamics 的速度/加速度为正、speech offset 非负；spring response 限制为 `0 < frequency_hz <= 10`、`0.5 <= damping_ratio < 1`；speech modulation 的 preset、点数、时间、delay 和数值范围与桌面 parser 相同；expression resource 不得与参数列表冲突。出站总 payload 继续受消息大小上限约束。桌面保留同一 parser 作为运行时防线，不代表两边可以接受不同计划。

## 7. 协议变更清单

这些消息在 Python 与 TypeScript 同一版本中同步切换。不要保留生产环境 intent 编译回退或长期双轨。

| 现有契约 | 目标契约 |
| --- | --- |
| `output.segment.v6` motion slot 携带 `engine.motion_intent.v4` | `output.segment.v7` motion slot 携带 `engine.parameter_plan.v3` |
| `output.segment_motion` 携带 v6 motion slot | 携带 v7 slot；原段身份和 pending/terminal 语义不变 |
| `olv.incremental_output.v1` motion update 携带语义 intent | `olv.incremental_output.v2` motion update 携带完整累计 `parameter_plan`；revision、`segment_start` 锚点和只追加语义不变 |
| `olv.pre_action.v1` motion 携带 intent | `olv.pre_action.v2` 携带 Adapter 生成的 `engine.parameter_plan.v3` |
| 有 Turn 的 `output.ambient_recipe` 下发配方让桌面组合 | `output.ambient_action` 携带原 `turn_id/message_id`，桌面绑定该 Segment playback clock |
| 无 Turn 的 `output.ambient_recipe` 下发 Provider 配方让桌面组合 | 同一 `output.ambient_action` 使用 `turn_id=null` 和独立 action id，桌面按现有 ambient admission 决策 |
| 无音频分析轨协议 | 新增 `output.audio_features` / `ag99.audio_features.v1`，支持完整文件与 OLV 的追加帧批次及 unavailable 终态 |
| 无桌面动作连续性输入契约 | 新增 `system.motion_runtime_context`，在参数计划启动/替换和模型/Profile 变更时发送紧凑连续性提示；Adapter 断连时清理，桌面重连且设置同步后重发最新快照。不含播放时钟，不查询、不轮询 |
| OLV 无动作时的 speech-only fallback | 新增一次性 `system.speech_only_motion_request/result`，仅在 OLV motion stream 已结束且无 plan 时触发；普通动作编译不使用该请求 |
| 无 Adapter ambient 调度终态回执 | 新增 `system.ambient_action_state`，只回传 admitted/rejected/completed/failed 事实 |

### 7.1 新增消息载荷最小形状

以下是执行者必须实现的字段下限；可增加有明确用途的诊断字段，但不得改变身份、所有权和终态语义。

**`output.segment.v7` motion slot**

```json
{
  "state": "present",
  "message_type": "engine.parameter_plan",
  "mode": "expressive",
  "source": "provider",
  "payload": {
    "schema_version": "engine.parameter_plan.v3",
    "model_id": "model-id",
    "profile_id": "profile-id",
    "profile_revision": 3,
    "timing": {
      "duration_ms": 900,
      "blend_in_ms": 100,
      "hold_ms": 500,
      "blend_out_ms": 300
    },
    "parameters": [
      {
        "axis_id": "head_yaw",
        "parameter_id": "ParamAngleX",
        "activation_at_ms": 0,
        "target_value": 54,
        "neutral_target_value": 50,
        "weight": 1,
        "source": "semantic_axis",
        "dynamics": {
          "max_velocity": 100,
          "max_acceleration": 500,
          "max_speech_offset": 0,
          "response": { "kind": "bounded" }
        }
      }
    ]
  }
}
```

原有 `pending`、`absent`、`failed` 状态保留；只有 `present.payload` 的 schema 和 message type 改为 parameter plan。`output.segment_motion` 的 envelope `turn_id/message_id` 必须和原 segment 一致，payload 继续只携带当前 schema 与最终 motion slot。

**`output.ambient_action`**

```json
{
  "schema_version": "ag99.ambient_action.v1",
  "action_id": "ambient-action-id",
  "expires_at_epoch_ms": 0,
  "source": "material_composition",
  "plan": {
    "schema_version": "engine.parameter_plan.v3",
    "model_id": "model-id",
    "profile_id": "profile-id",
    "profile_revision": 3,
    "mode": "idle",
    "emotion_label": "calm_companion",
    "timing": {
      "duration_ms": 900,
      "blend_in_ms": 100,
      "hold_ms": 500,
      "blend_out_ms": 300
    },
    "parameters": [
      {
        "axis_id": "head_yaw",
        "parameter_id": "ParamAngleX",
        "activation_at_ms": 0,
        "target_value": 54,
        "neutral_target_value": 50,
        "weight": 1,
        "source": "semantic_axis",
        "dynamics": {
          "max_velocity": 100,
          "max_acceleration": 500,
          "max_speech_offset": 0,
          "response": { "kind": "bounded" }
        }
      }
    ]
  }
}
```

这是 Adapter 给桌面的一次候选，不是命令确认或播放事实。Profile/model 身份以嵌套的 parameter plan 为唯一权威，外层不得重复。有 Turn 时 envelope 的 `turn_id/message_id` 必须等于原 Segment 身份，`action_id` 在该 Segment 内唯一；桌面须等该 Segment timeline 开始后再接纳，不得创建第二个时钟。无 Turn 时 envelope `turn_id` 必须为 null，envelope `message_id` 等于 `action_id`。桌面回报 `system.ambient_action_state` 时使用相同 `action_id`，状态限制为 `admitted`、`rejected`、`completed`、`failed`、`released`；`reason` 仅在非正常结果时提供。Adapter 不得据此重放或伪造参数计划的执行。

**`system.motion_runtime_context`**

```json
{
  "schema_version": "ag99.motion_runtime_context.v1",
  "revision": 12,
  "model_id": "model-id",
  "profile_id": "profile-id",
  "profile_revision": 3,
  "last_plan_axes": {
    "head_yaw": "positive"
  }
}
```

`last_plan_axes` 是桌面最近一次确认启动的参数计划中方向非 neutral 的 axis 到方向映射，只用于 governor 的重复方向衰减；动作播放结束后仍保留为“上一个计划”提示，直到新计划替换或模型/Profile 改变。`revision` 在桌面运行时实例内单调递增。消息在参数计划启动/替换和模型/Profile 变更时发送；断连后 Adapter 清理旧上下文，桌面在连接与设置同步完成后重发最新快照。消息不随播放终态清空，不含 playback/run ledger、音频时钟字段，也不请求响应。Adapter 只保留最新 revision，并且只在模型/Profile 身份匹配时应用。桌面继续独占 PlaybackTimeline、参数释放和实际播放终态。

**Motion Lab preview request**

Motion Lab 继续使用现有 HTTP preview endpoint 和 `system.motion_preview` 桌面请求。HTTP 请求只能携带原始 intent/轴编辑值，不能携带 `compiled_semantic_motion`。Pose 最小形状如下；sequence 使用同一公共字段并把 `axis_values` 换成合法的 `motion_steps`：

```json
{
  "motion": {
    "schema_version": "engine.motion_intent.v4",
    "model_id": "model-id",
    "profile_id": "profile-id",
    "profile_revision": 3,
    "mode": "expressive",
    "emotion_label": "manual_tuning",
    "intent_tags": ["preview"],
    "duration_hint_ms": 900,
    "axis_values": {
      "head_yaw": 0.25
    }
  }
}
```

`ControlPanelApp.vue` 可把编辑器当前的轴值、情绪标签和时长序列化为该 raw intent DTO；它不运行 semantic compiler、参数绑定、曲线采样或 performance governor。Adapter 检查提交的模型/Profile revision 等于当前权威快照，再调用 MotionPlanService，并通过 `system.motion_preview` 发送已编译 parameter plan。历史 parameter plan 的“原样重播”仍只做计划校验后透传；旧样本若没有原始 intent，只能重播，不能假装可以从 `compiled_semantic_motion` 作为生产编译输入。

**OLV speech-only request/result**

完整文件段若没有动作且有可用语音跟随 Profile，Adapter 在发布 `output.segment.v7` 前直接编译 speech-only plan。OLV 在 motion stream 正常结束、没有任何 plan revision 时，Desktop 才发送一次下面的 request；普通动作编译和有 motion revision 的段不发送：

```json
{
  "schema_version": "ag99.speech_only_motion_request.v1",
  "request_id": "request-id",
  "core_turn_id": "core-turn-id",
  "persona_result_id": "persona-result-id",
  "segment_index": 0,
  "stream_id": "motion-stream-id",
  "model_id": "model-id",
  "profile_id": "profile-id",
  "profile_revision": 3
}
```

request 的 WebSocket 信封 `turn_id` 与 OLV frontend Turn 一致，`message_id` 与段消息 ID 一致。Adapter 只接受当前 writer、当前 motion stream 已 completed 且从未发布 plan 的 request；以 writer 中已收集的段文本/音频长度和当前 Profile 快照编译。`system.speech_only_motion_result` 使用相同信封身份，payload 必须回带 `request_id`、Core Turn/Persona result/segment/stream 身份、Profile 身份和 `state: present|failed`；present 携带 `engine.parameter_plan.v3`，failed 携带稳定 reason。Desktop 用 request id、stream/segment 身份、Profile revision 和本机当前 PlaybackTimeline 二次校验；若动作段已终态或 plan 已被其他动作占用就丢弃，否则使用本机当前时钟启动一次。Adapter 不接收 elapsed time，不控制播放生命周期。request 最多等待 250 ms，不阻塞音频；超时/失败时桌面记明确的 speech-only fallback unavailable 诊断，不在 TS 本地重新编译。

result payload 使用严格联合 DTO：两种状态都含 `schema_version`、`request_id`、`core_turn_id`、`persona_result_id`、`segment_index`、`stream_id`、`model_id`、`profile_id` 和 `profile_revision`；`state: present` 必须且只能额外含完整 `engine.parameter_plan.v3` 的 `plan`，`state: failed` 必须且只能额外含非空、限长 `reason`。WebSocket envelope 的 `turn_id/message_id` 还必须分别匹配 OLV frontend Turn 和 segment message ID。禁止接受 plan/reason 同时存在、身份字段不匹配或未登记 stream 的响应。

实施要求：

1. 在 `schema_manifest.json` 将 `output_segment` 更新到 `output.segment.v7`、`pre_action` 更新到 `olv.pre_action.v2`，新增 `incremental_output=olv.incremental_output.v2`、`audio_features=ag99.audio_features.v1`、`ambient_action=ag99.ambient_action.v1`、`motion_runtime_context=ag99.motion_runtime_context.v1`、`speech_only_motion=ag99.speech_only_motion.v1`。motion context 是单向事件；speech-only request/result 使用固定子类型和严格校验。
2. 当前已核对的 Adapter 与 Stream Host 路径均无 `output.idle_motion` producer；不登记该 schema，环境动作统一使用 `output.ambient_action`。
3. 更新 `schema_versions.py`、Adapter parser/constants、生成脚本中的 `EXPORT_NAMES` 和 `frontend/src/types/protocolSchema.generated.ts`。
4. `output.segment.v7` 更新 `protocol.ts` slot 类型、`inboundPayloads.ts` 校验、`inboundOutputDispatcher.ts`、`deferredMotionProtocol.ts` 与 SessionStore material 类型。
5. OLV v2 更新 Adapter writer/解析入口、`frontend/src/adapter-connection/inbound/incrementalOutputProtocol.ts`、运动流接收器及清理逻辑。保留现有文本/音频序号、AudioCredit 和 motion terminal 规则。
6. `output.ambient_action`、pre-action v2、motion runtime context、speech-only request/result 和 feature-track 事件必须各自有严格键、大小和数值边界校验；身份以 WebSocket 信封和 payload 一致性检查为准。
7. **已完成：**`scripts/check_protocol_schema_manifest.py` 只检查 Adapter manifest 与 TypeScript 生成类型；旧 runtime-core/C++ 协议不属于当前脚本或迁移范围。
8. `engine.parameter_plan.v3` 的字段语义本身不变；只有外层消息 slot/OLV/feature contracts 变更。`output.speech.cues` 继续原样表示语义 cue。

## 8. 分阶段实施顺序

### Phase 0：盘点、门槛和契约冻结

**状态：源码调用点盘点完成，性能与现场基线未完成。**已核对 Adapter、桌面和当前部署的 Stream Host；未发现独立 `output.idle_motion` 协议生产者，环境动作使用 `output.ambient_action`。本地 CPU/延迟基线、真实 TTS 对照、目标桌面资源数据及嘴型观感验收记录尚未完成。

1. **源码盘点完成：**已核对 TS 编译/组合入口和 OLV speech-only 路径；当前未发现遗漏的 TS 生产 compiler/composer，也未发现 `output.idle_motion` producer。真实 OLV 时序和身份清理仍需运行验收。
2. 录制当前基线：固定 10 段覆盖静音、清晰普通话、快慢语速、轻声、笑声/叹气和不同音色的 TTS 文件；记录完整 TTS 与 OLV 首音延迟 p50/p95、Electron renderer CPU、Adapter CPU/内存、GPU 显存基线和嘴型观感。
3. 在 Python CPU 上实现当前 DSP 的离线 WAV 与分块 PCM 对照；测持续流 real-time factor、第一批帧时间、队列高水位、输出时间戳偏差及并行运行向量化服务时的显存增量。
4. 冻结 audio feature、motion context、speech-only request/result 和 plan delivery schemas；确认 late OLV、打断、配置/Profile 切换的身份与失效规则。motion context 不得包含音频时钟，也不得作为 OLV 编译前置条件。
5. 若 CPU DSP 无法通过 §5.1 门槛，先暂停音频生产切换，报告瓶颈及实测差异；不得擅自引入模型或 GPU 运行时。其余 Adapter compiler 工作可单独进行，不能宣称音频迁移完成。

**完成条件：**基线记录、Python DSP 对照结果、完整调用点清单和协议草案都能由源码/测量复核；未完成时不删 TS 算法。

### Phase 1：音频特征服务

**状态：实现与源码诊断已接入，真实桌面验收未完成。**Adapter 侧记录特征批次/范围，Electron 侧记录按段采样；Live2D 诊断跳过零强度帧，并对每段最多两帧记录 Mixer 解析值、Physics/Pose 后的帧暂存值和提交到 Cubism 的值。不要重复搭建已有 Runtime、协议或消费链。嘴型现场验收与 CPU/延迟基线仍需完成。Phase 2 的静态编译迁移可继续，但不得把 Phase 1 标记为完成。

1. 确认 Adapter 与 Electron 运行版本、实际模型和 `_lipsync` 状态；分别记录完整 WAV 与 OLV 测试。
2. 为一段真实 TTS 建立有界诊断摘要，沿相同身份记录 Adapter 特征状态/数值范围、Electron 接收与拒绝、播放采样值、模型参数配置、Mixer 解析值、Physics/Pose 后帧暂存值及最终提交值。
3. 根据第一个失败边界修复：Adapter 无有效帧、身份/时序错配、特征生产迟到、参数未配置/关闭，或 Cubism 写入被覆盖。120 ms 只允许作为播放起播等待上限，不能把等待超时当作永久不可用；保持分析故障与音频播放解耦。
4. 在同一模型上重新验收完整 WAV 和 OLV 的嘴型开合与同步，并验证打断清理和无 LipSync 参数模型的正常播放。
5. 记录 CPU/内存、首帧等待和真实观感结果；没有目标桌面结果前不得标记 Phase 1 完成，也不得删除/替换任何实际仍在生产使用的路径。

**验收：**完整文件和 OLV 都能以音频时间戳驱动嘴型；中断/断连清理正确；分析故障时音频、字幕、Turn 和 playback terminal 均正常；§5.1 延迟、队列和质量门槛通过。

### Phase 2：MotionPlanService 与输入上下文

**状态：Adapter 生产编译路径已接通，旧 TS compiler 已从生产源码删除；行为 parity 未验收。**Python `MotionPlanService` 编译 `motion_steps`、关系约束、性能预算、sequence tracks 和语音姿态，并在各生产边界生成参数计划。旧 TS 的 performance schedule、资源策略和连续性实现不再是运行时回退；没有完整对照证据时不得声称等价替换。

1. **代码迁移完成：**统一 DTO、Profile context、MotionPlanService 和结果校验在 Python Adapter；Electron 只解析、校验和执行。
2. 行为 parity 仍需用固定输入/输出样本或真实目标模型复核。由于 TS compiler 已从生产树删除，不建立长期 TS/Adapter 双编译运行路径；如需重现历史行为，应使用 Git 历史版本做离线取证。
3. 覆盖至少这些公共输入输出样本：单轴姿态、多轴关系图、表达强度下限、timed sequence、speech-only、performance curve、有/无连续性提示、非法轴或超限计划。
4. **代码已接通：**编译从 Adapter 当前 Profile/settings/catalog 读取快照；单向 `system.motion_runtime_context` 经过严格校验，按 revision 拒绝旧更新，按模型/Profile 身份限制使用，断连清理并在重连同步后重发桌面最新快照。目标模型上的 governor 行为和 TS/Python parity 仍需实测；不要增加 query/result、时间戳/TTL 或音频时钟字段。
5. Web preview API 调用统一 MotionPlanService；UI 提交 raw intent/轴编辑值，不再生成或提交 `compiled_semantic_motion` 作为生产计划。

**验收：**八类 fixtures 的失败原因、Profile 身份、参数集合、关键帧和时长与现行 TS 在约定容差内；坏 Profile/非法轨迹被拒绝；目标模型的实际预览无明显行为退化。

### Phase 3：普通输出与延迟动作

**状态：普通输出和迟到动作都在 Adapter 编译。**编译使用最终语义文本、可用音频时长和当前 Profile/设置快照；缓存时长不可用时从缓存音频文件读取。输出协议只携带 v3 计划允许的 `diagnostics.warnings`。当前生产段没有可追溯的 `conversation_expression` 或 `speech_cues` 输入，编译器不推断这些值。

1. 保持编译位于 `OutputSegmentCoordinator` 的输出槽生成边界；普通文本和音频不等待额外的桌面往返。
2. 延迟结果沿用原 `turn_id/message_id`，使用缓存段文本及缓存音频时长；数据缺失时保留现有延迟语义，不根据猜测补充编译输入。
3. Adapter 侧编译异常只写入 motion failed reason；普通文本、音频缓存和 Turn 成功条件按现有契约工作。

**代码状态：**普通/迟到输出槽生成 Profile identity 匹配的 v3 参数计划和 warning 诊断。无动作 speech-only、迟到、打断/断连仍需目标环境验收。

### Phase 4：OLV、Pre-action、Idle 和 Preview

**状态：生产入口迁移完成。**Adapter 在 OLV motion revision 发送前调用 MotionPlanService，Pre-action 发送 Adapter 编译结果；空且完成的 motion stream 可单次请求 speech-only plan。环境动作统一经 `output.ambient_action`；Web Motion Lab raw intent 由 Adapter 编译，桌面只复核并执行计划。

1. **已接通：**每个累计 motion prefix 由 Adapter 编译为 parameter plan revision；`IncrementalOutputSession` 保持 stream identity、revision、去重和 wire send。
2. **已接通：**OLV motion stream completed 且从未发布 plan 时，Desktop 只发一次 speech-only request；Adapter 核验 writer/stream/Profile 后编译返回 plan。超时或桌面 Timeline 终态后拒绝结果，不触发 TS 编译。
3. **已接通：**Pre-action provider/fallback 通过 MotionPlanService 生成计划；保留 request expiry 和取消生命周期。
4. **已核对：**当前 Adapter 与已部署 Stream Host 均无 `output.idle_motion` producer，桌面源码也无对应 parser；环境动作统一使用 `output.ambient_action`，不新增另一条协议。
5. **已接通：**Web Motion Lab/tuning UI 提交原始 intent/轴编辑 DTO 给 Adapter；Adapter 编译后通过现有 desktop preview request 执行。
6. 对过期/离线 desktop/忙碌 preview 维持明确 rejection，不由 UI 本地偷偷编译绕过。

**代码状态：**OLV prefix、speech-only fallback、Pre-action 和 preview 均由 Adapter 编译并保留身份约束。真实 Provider、音频时序、取消/迟到和模型效果仍需实机验收。

### Phase 5：素材组合与环境动作策略

**状态：Adapter 生产路径已完成迁移。**`MaterialMotionComposer`、曲线缓存/读取与 MotionPlanService 接在 Adapter；`AmbientMotionScheduler` 注册在现有 Feature Runtime。桌面保留 Director 准入、释放和反馈，不持有 composer 或策略 scheduler。

1. **已完成：**素材 recipe、allowed axes、seed、catalog 过滤和 parameter atom 选择位于 `motion/material_composer.py`。
2. **已完成：**Adapter 从登记模型资源读取 `.motion3.json` 曲线并复用有界缓存。
3. **已完成：**Feature Runtime 与 `OutputSegmentCoordinator` 调用素材 composer + MotionPlanService，发送 `output.ambient_action` 参数计划。
4. **已完成：**环境候选来源、时机和冷却位于现有 Feature Runtime；没有新增 FeatureManager。
5. Desktop `AmbientActionDirector` 保留忙闲检查、expiry、重复动作拒绝、混合接纳和渐出；通过 `system.ambient_action_state` 报告必要生命周期事实，Adapter scheduler 不持有 playback ledger。

**验收：**纯本地 ambient、素材 ambient、用户对话开始时释放、模型/Profile 更换、动作过期、desktop 拒绝/完成都正确；Web 面板可控制既有 Adapter feature。

### Phase 6：删除 TS 计算实现并完成验收

**状态：源码迁移已完成；运行验收尚未完成。**旧 `AnalyserNode` / TS 口型分析实现此前已经不在 `frontend/src`；剩余 TS compiler/composer/ambient scheduler 已按调用搜索删除。

1. 用 `rg` 搜索 `compileParameterMotionIntent`、`compileSemanticMotion`、`compileModelParameterPlan`、`prepareMaterialMotionAction`、`composeMaterialMotion`、`loadMaterialMotionCurves` 和 `AnalyserNode`，确认无生产调用。
2. **已完成：**删除 `frontend/src/model-engine/compiler/`、`composer/`、`runtime/speechOnlyMotion.ts` 与旧 ambient scheduler；历史 DTO parser 已移入 `model-engine/history/`。
3. **已完成：**保留桌面侧 PlaybackTimeline、活动段身份、Director 准入/释放及 parameter mixer；这些不是编译实现。
4. **已完成：**当前架构、状态、Adapter README 和协议说明已更新为 Python 计划生产边界。
5. `39b484c3` 已提交，post-commit hook 已将 Adapter 部署到 AstrBot；需重载插件。本轮 Electron `npm run build`、uv 环境 Python 3.12 compileall、Ruff 对 `motion_intent.py` 的检查和 protocol manifest 检查均已通过。仓库内 Web Motion Lab 构建产物包含 raw `engine.motion_intent.v4` 输入与 `engine.parameter_plan.v3` 结果路径；真实桌面播放仍未验收。
6. **本轮清理完成：**删除 TS 与 Python 中均无引用的 `MAX_IDLE_MOTION_STEPS`，并修正记录参数计划预览的来源标签。保留 `compiled_semantic_motion` 调参样例/诊断 DTO；实际回放使用单独的 `engine.parameter_plan.v3`。

**代码完成条件：**生产 TS 没有 motion compiler/composer 或 raw audio analyzer；Python 是唯一语义计划/特征生产者；TypeScript 负责校验、按时钟执行和渲染。该条件已满足。全计划最终验收仍需 TS/Python 行为 parity 证据、目标桌面嘴型诊断以及真实 TTS/OLV/打断场景记录。

## 9. 失败处理与资源限制

- 音频分析失败、DSP 初始化失败、队列满或 feature event 迟到：仅把该段语音动画标为 unavailable；音频照常播放，不能等待无限期或触发 JS 分析回退。
- 动作 compiler/Profile/catalog 失败：只让当前动作失败；不伪造默认 Profile、不忽略身份 mismatch、不把语义 intent 原样当作计划执行。speech-only fallback 请求失败或过期时不启动 JS 编译回退。
- Adapter 断连或客户端不接受新 schema：握手应明确失败并提示两端版本不匹配。一次发布必须包含匹配的 Adapter/Frontend；不维护两代协议并行。
- 对每段音频限制 PCM 队列字节数、特征帧数和 pending task 数；对 motion curve cache、计划尺寸和 OLV revision 次数沿用现有上限或明确的小上限。
- 日志只记录 DSP 版本/配置摘要、段身份、采样率、耗时、队列高水位和失败码；不得记录整段 PCM 或整份音频特征正文。

## 10. 不迁移与明确不做

- 不迁移 PlaybackTimeline、音频输出、音频/动作设备控制、Turn/Segment ledger、`playback_finished`、打断/暂停/恢复处理。
- 不迁移 `ActiveParameterMixer`、`AmbientActionDirector` 的实际播放准入与释放、Cubism 参数提交、Physics、Pose、Expression、Blink、渲染帧循环。
- 不把模型资源执行改造成参数计划；不改 Live2D 模型格式或增加 3D/其他 renderer 工作。
- 不把麦克风 ASR/VAD、输入 PCM、旧 C++ Native Runtime 或旧协议纳入本计划。当前 TS/Adapter 工作不为 C++ 保留兼容、回退或双实现路径；C++ 也不是本计划的行为基线或验收对象。
- 不通过 Base64 上传/转发音频；不调用通用对话模型分析每个音频块；本次不新增神经网络、CUDA 推理依赖或远程音频分析服务。
- 不新增第二个 ambient timer manager、第二个 playback clock、第二个 profile/config store、TS/Adapter 长期双编译分支。

## 11. 当前收尾与下一步建议

Adapter 迁移生产代码和 TS 控制页职责拆分已完成。本轮按 Adapter 的普通输出、OLV、speech-only、Pre-action、环境动作、素材动作和 Web preview 调用链复核，没有发现需要新增 Adapter 迁移实现的静态缺口；不以静态检查宣称 Python/TS 行为 parity 或真实嘴型已验收。当前 TypeScript 源码与 AstrBot 控制页 bundle 已更新，服务端/桌面端现场联调由用户执行。

本轮静态检查结果：

- `npm run typecheck`：通过，覆盖 renderer、WebSDK 和 Node 配置。
- AstrBot 控制页 Vite 生产构建：通过；`views/control-panel/index.html` 已引用新 JS/CSS bundle。
- `uv run --no-project --python 3.12 python -m compileall -q astrbot_plugin_ag99live_adapter`：通过。
- 旧 TS 语义 compiler、素材 composer、环境 scheduler 和 `AnalyserNode` 生产实现仍未发现；Adapter 是唯一的音频特征与动作计划生产端。
- 本轮没有修改 Adapter Python 代码、协议 schema 或桌面播放/渲染职责；没有运行服务器/客户端集成测试。

接下来由用户按以下顺序完成现场验收：

1. **确认运行版本。**部署并重载包含 `18c4d6b4` 队列修复的 Adapter，更新控制页与桌面端，确认协议版本匹配及实际加载模型。旧日志只能作为修复前证据。
2. **验证控制页职责拆分。**打开动作实验室，检查 Motion Lab 事件连接；切换页面、切换桌宠实例、隐藏/恢复浏览器后确认订阅与状态归属正确。检查 Profile 加载/保存、样本同步/保存/删除及动作预览，确认旧实例迟到的请求不会覆盖当前界面。
3. **复测音频特征与嘴型。**分别测试完整 WAV 与 OLV。沿同一 Turn/Segment 核对 Adapter 特征状态和范围、Electron 接收/采样数量及缺失数、最终口型参数贡献和音频播放时序；检查长段持续开合及打断清理。
4. **验收动作生产路径。**覆盖普通动作、延迟动作、OLV revision、speech-only、Pre-action、ambient/material 和 Motion Lab preview；确认 Adapter 输出参数计划，桌面仍独占准入、播放时间线、混合和释放。
5. **基于现场证据处理问题。**若出现失败，提供同一身份下的 Adapter 与桌面日志，按第一个失败边界修复；没有现场问题时不新增回退链路，也不把静态检查作为功能等价证明。
6. **体验稳定后再测资源收益。**记录 Adapter CPU/内存、Electron renderer CPU 和首批特征延迟。缺少迁移前同场景基线时只报告当前数据，不宣称性能提升。
7. **C++ 不进入以上任何一步。**旧 Native 协议、CTest、行为和能力不作为 TS/Adapter 迁移约束；未来 C++ 重建另开计划。

## 12. 最终验收矩阵

| 场景 | 必须观察到的结果 |
| --- | --- |
| 完整 TTS 文件 | Adapter 文件分析轨和音频同段同身份；起播延迟在门槛内；桌面按音频时钟驱动嘴型 |
| OLV 流式 TTS | 原始 PCM 发送不等待 DSP；特征批次单调追加；嘴型不抢占/延迟音频 |
| Live2D 模型未配置口型参数 | 音频与 speech posture 正常；mouth parameter 写入为空 |
| DSP 失败/拥塞 | 本段 feature unavailable；音频、文本、Turn/播放终态正常；不启动 JS 或神经网络回退 |
| 普通语义动作 | Adapter 输出 v7 的 `engine.parameter_plan.v3`；Electron 不调用 compiler |
| 延迟动作/OLV revision | 原 segment identity、prefix/revision/anchor 保持；桌面用本地 timeline 拒绝过期结果，不查询 Adapter 播放时钟 |
| Speech-only fallback | 完整文件 absent 段由 Adapter 在发布前编译；OLV 仅在无 plan 的 motion stream completed 后单次请求，超时不回退到 TS |
| Pre-action/Ambient | Adapter 生成计划；桌面只对真实运行状态做 admission/mix/release。环境动作使用 `output.ambient_action`，不依赖独立 idle-motion wire |
| Preview/tuning | UI 发送原始输入到 Adapter；Adapter 生成计划；桌面执行同一计划 |
| Profile/settings 更新 | 旧快照结果被丢弃；新计划只引用同一有效 model/Profile/settings revision |
| 连续动作交接 | governor 使用桌面最近启动计划提供的有界 hint；桌面仍独立执行 continuity handoff，motion context 不携带音频 elapsed/duration |

## 13. 源码索引

- Audio：`frontend/src/live2d/lipSyncTimelineSink.ts`、`frontend/src/live2d/WebSDK/src/speechsignalruntime.ts`、`frontend/src/live2d/WebSDK/src/activeparameterruntime.ts`、`frontend/src/playback-timeline/speechOutputRuntime.ts`、`frontend/src/app/conversationPlaybackAudioRuntime.ts`
- Audio Adapter：`astrbot_plugin_ag99live_adapter/runtime/output_segment_coordinator.py`、`runtime/incremental_output.py`、`services/media_service.py`、`protocol/binary_audio.py`
- Desktop motion execution：`frontend/src/model-engine/runtime/motionStart.ts`、`frontend/src/model-engine/runtime/motionRuntimeScheduler.ts`、`frontend/src/model-engine/ambient/ambientActionDirector.ts`、`frontend/src/adapter-connection/inbound/ambientActionProtocol.ts`、`frontend/src/live2d/WebSDK/src/parametermixer.ts`、`frontend/src/live2d/WebSDK/src/activeparameterruntime.ts`
- Motion Adapter：`astrbot_plugin_ag99live_adapter/motion/`、`live2d/scanner/motion_scan.py`、`live2d/scanner/scan.py`、`runtime/state.py`、`runtime/output_segment_coordinator.py`、`runtime/deferred_motion.py`、`runtime/incremental_output.py`、`runtime/pre_action.py`、`runtime/passive_behavior.py`
- Web preview：`astrbot_plugin_ag99live_adapter/web_control.py::preview_motion`、`platform_adapter.py::request_motion_preview`、`frontend/src/web-control/ControlPanelApp.vue`
- Protocol：`astrbot_plugin_ag99live_adapter/protocol/schema_manifest.json`、`protocol/schema_versions.py`、`frontend/src/types/protocolSchema.generated.ts`、`scripts/check_protocol_schema_manifest.py`
