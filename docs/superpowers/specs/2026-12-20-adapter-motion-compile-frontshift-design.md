# TS 前端计算迁移到 Python Adapter 实施规格

- 编写日期：2026-12-16
- 状态：执行规格，适用于 AG99live 当前 TypeScript 桌面端与 Python Adapter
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
- Electron 当前在 `frontend/src/live2d/lipSyncTimelineSink.ts` 约 30 Hz 从 `AnalyserNode` 取波形和频谱，计算 RMS、语音能量、重音、口型开合/圆唇/展唇。
- `frontend/src/live2d/WebSDK/src/speechsignalruntime.ts` 继续对这些值做 voiced 滞回、头/身体语音包络、重音包络和姿态相位。只迁走 FFT/RMS 而保留这批音频派生计算，不算完成。
- `frontend/src/playback-timeline/speechOutputRuntime.ts` 建立音频输出图；`frontend/src/app/conversationPlaybackAudioRuntime.ts` 将音频与 lip-sync 时间线连接。它们拥有桌面播放职责，不是分析服务。

### 3.2 动作链路

- Semantic compiler 入口是 `frontend/src/model-engine/compiler/compileParameterMotionIntent.ts`，内部先运行 `compileSemanticMotion.ts`，再运行 `compileModelParameterPlan.ts`。
- Compiler stage 包括意图/Profile 校验、轴解析、强度、模式、关系图、参数绑定、参数轨迹、资源策略、语音姿态、时序、performance schedule 和 performance governor。
- 素材组合在 `frontend/src/model-engine/composer/materialMotionComposer.ts`、`materialMotionAction.ts`、`materialMotionPlan.ts` 和 `motionMaterialCurve.ts`。
- Adapter 已在 `live2d/scanner/scan.py`、`motion/material_catalog.py` 和 `runtime/state.py` 生成并持有模型 Profile、动作库和素材目录；但当前下发模型摘要仍包含这些前端组合器所需的数据。
- 素材组合器还会从 `model_url` 读取已登记的 `.motion3.json`。迁移后 Adapter 应从选中模型目录读取文件，不通过 Electron HTTP 再取一次。
- 动作计划最终由桌面端执行。`mergeContinuityHandoff` 使用实际在播的参数计划；它属于执行交接，保留在桌面端。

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
3. 先提交覆盖起播预缓冲窗口的特征，再发布音频段；后续特征在音频播放期间继续生成。DSP 处理不阻塞共享 Turn 锁。
4. 起播最多等待 120 ms。超时后音频仍正常发布，lip-sync 轨标记 `unavailable`，本段不再尝试迟到的特征回补。
5. 文件剩余特征以有界批次发送，消息顺序和 `t_ms` 单调递增。

**OLV PCM**

1. 在 `IncrementalOutputSession.append_audio` 收到原始 PCM bytes 后，把不可变块及 `sample_offset` 非阻塞提交给 AudioAnalysisRuntime。
2. 现有 `output.audio_stream_*` 二进制帧仍按现状发送；不要 Base64 编码 PCM，也不要等待 DSP 分析后才发送音频。
3. 分析任务不得持有 `_audio_lock`/共享 `_lock`，不得占用/延迟 AudioCredit。用有界队列；满载时丢弃后续分析特征并标记本段 lip-sync 不可用，音频和文本照常完成。
4. 桌面复用现有 PCM 起播预缓冲：音频达到原有预缓冲条件后，最多再等 120 ms 获取覆盖首帧的特征；超时就正常起播并标记特征不可用，不因此延迟音频流发送。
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

### 6.2 所有必须改用 Adapter 编译的入口

| 当前入口 | 当前 TS 接入 | 目标处理 |
| --- | --- | --- |
| 普通对话动作 | `output.segment.v6` 的 motion slot -> `useModelEngine` / `motionStart.ts` | `OutputSegmentCoordinator` 发布前编译；桌面直接接收 plan |
| 延迟动作结果 | `DeferredMotionDelivery` -> `output.segment_motion` | Adapter 在延迟发送前编译；身份仍使用原 Turn/Message |
| OLV 动作初始值及累计 revision | `IncrementalOutputSession.publish_motion_result` -> `watchStreamedExpression.ts` | Adapter 对完整累计前缀逐次编译并发 plan revision；保留原 segment 锚点、revision 顺序和终态 |
| Pre-action | `runtime/pre_action.py` 发 intent -> `useModelEngine.startPreAction` 编译 | Provider/fallback intent 校验后，axis/sequence 意图由同一服务编译为 plan；已登记 `motion_resource_id` 仍走已有资源执行契约，不改造成参数轨迹。保留 request id 和 expiry |
| Idle motion wire | `idleMotionProtocol.ts` 支持 `output.idle_motion` semantic intent；当前仓库未发现对应的一方 Adapter 发送点 | Phase 0 搜索确认实际生产者；有活动来源时必须在 Adapter 编译后发送 plan。若没有活动来源，Phase 6 删除未使用的 TS parser/observer，不为它新增 producer |
| 本地 ambient 候选 | `ambientActionScheduler.ts::createLocalCandidate` 构造 intent，再由桌面编译 | 计时/候选生成迁至现有 Feature Runtime；Adapter 直接发送 plan，桌面只做实际接纳/释放 |
| 对话段素材动作 | `OutputSegmentCoordinator._publish_material_recipe` 发有 Turn 的 `output.ambient_recipe` -> `useModelEngine.prepareInteractionMaterialRecipe` | 保留 Adapter 当前 recipe 选择；Adapter 立即组合/编译，并发有 Turn/原 message_id 的 `output.ambient_action`。桌面等原 Segment timeline 起播后接纳 |
| 主动素材动作 | `passive_behavior.py` 的 AstrBot Provider 选 recipe -> 无 Turn 的 `output.ambient_recipe` -> `ambientActionScheduler` | 保留 AstrBot Provider 的 recipe 选择；Adapter Feature Runtime 负责接收、组合/编译和调度，发无 Turn 的 `output.ambient_action`。桌面 Director 只负责实际接纳/释放 |
| Ambient 定时策略 | `ambientActionScheduler.ts` 的 timer/cooldown/候选选择 | 后续阶段迁入现有 `FeatureRuntimeManager` 的一个静态注册 feature；通过新 `system.ambient_action_state` 汇报 admitted/rejected/terminal 事实。不要在 Adapter 复制桌面动作 ledger |
| Web Motion Lab / Profile tuning 预览 | `ControlPanelApp.vue` 发送原始 intent；轴调整预览在浏览器构造 `compiled_semantic_motion` | UI 将编辑值序列化为原始 `engine.motion_intent.v4.axis_values`/`motion_steps`，发送到现有 Adapter preview API；Adapter 校验 Profile 身份并调用统一 compiler，再通过现有 `system.motion_preview` 发送 parameter plan。只读 `compiled_semantic_motion` 可作为结果/样本 DTO，不作为执行输入 |
| Speech-only motion | `useModelEngine.ts` 在时间线开始/时长就绪时确认该段无其他动作，再由 `speechOnlyMotion.ts` 构造并编译 | 完整文件路径由 Adapter 在发布段前为无动作段生成 speech-only plan。OLV 路径由桌面在 motion stream 完成且无 plan 后发送一次 `system.speech_only_motion_request`；Adapter 使用已登记段身份和当前 Profile 编译并返回对应 plan。该单次请求只用于 OLV 的无动作 fallback，不参与普通动作和每个 OLV revision |
| 手工预编译参数计划 | 已有 `engine.parameter_plan.v3` | 只做 schema/Profile 身份校验后透传，不二次编译 |
| 完整 Live2D Motion Resource | `resourceCatalog.ts` / `playMotionResource` | 仍走已有注册资源执行链；不是语义编译器，不得转换成第二套参数轨迹 |

环境动作策略迁移要晚于计划下发链稳定。桌面保留 `AmbientActionDirector`，由它检查当下连接、模型加载、用户/语音输入、对话、预览、活动动作和过期时间，并拥有参数级渐出。Adapter Feature Runtime 只拥有周期、冷却、recipe、局部候选和下一次触发决策。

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
- `system.motion_runtime_context` 只携带桌面最近一次实际启动参数计划的紧凑连续性提示。Adapter 用 revision、模型/Profile 身份和接收时间检查新鲜度；它不是 playback ledger，不含音频时间线，也不能触发 playback terminal。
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
| 无桌面动作连续性输入契约 | 新增 `system.motion_runtime_context`，只在参数计划启动、替换或清除时发送紧凑连续性提示；不含播放时钟，不查询、不轮询 |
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

`last_plan_axes` 是桌面最近一次确认启动的参数计划中方向非 neutral 的 axis 到方向映射，只用于 governor 的重复方向衰减；动作播放结束后仍保留为“上一个计划”提示，直到新计划替换或模型/Profile 改变。`revision` 单调递增。消息在参数计划启动/替换和模型/Profile 变更时发送，不随播放终态清空；它不含 playback/run ledger、音频时钟字段，也不请求响应。Adapter 只保留最新 revision。桌面继续独占 PlaybackTimeline、参数释放和实际播放终态。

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
2. `output.idle_motion` 有活动 producer 时，为直接承载计划的载荷登记 schema；没有 producer 时不要添加这个协议。
3. 更新 `schema_versions.py`、Adapter parser/constants、生成脚本中的 `EXPORT_NAMES` 和 `frontend/src/types/protocolSchema.generated.ts`。
4. `output.segment.v7` 更新 `protocol.ts` slot 类型、`inboundPayloads.ts` 校验、`inboundOutputDispatcher.ts`、`deferredMotionProtocol.ts` 与 SessionStore material 类型。
5. OLV v2 更新 Adapter writer/解析入口、`frontend/src/adapter-connection/inbound/incrementalOutputProtocol.ts`、运动流接收器及清理逻辑。保留现有文本/音频序号、AudioCredit 和 motion terminal 规则。
6. `output.ambient_action`、pre-action v2、motion runtime context、speech-only request/result 和 feature-track 事件必须各自有严格键、大小和数值边界校验；身份以 WebSocket 信封和 payload 一致性检查为准。
7. 当前 `scripts/check_protocol_schema_manifest.py` 还包含旧 runtime-core/C++ 检查。本任务将该脚本收窄到 Adapter manifest 与 TypeScript 生成文件；不为它修改或新增任何 C++ 协议代码。
8. `engine.parameter_plan.v3` 的字段语义本身不变；只有外层消息 slot/OLV/feature contracts 变更。`output.speech.cues` 继续原样表示语义 cue。

## 8. 分阶段实施顺序

### Phase 0：盘点、门槛和契约冻结

1. 对照 §3 和 §6.2 搜索每个 TS 编译/组合调用点，补齐本规格遗漏的生产入口后再动代码；单独确认 OLV 无动作时 speech-only request 的时序和身份清理。
2. 录制当前基线：固定 10 段覆盖静音、清晰普通话、快慢语速、轻声、笑声/叹气和不同音色的 TTS 文件；记录完整 TTS 与 OLV 首音延迟 p50/p95、Electron renderer CPU、Adapter CPU/内存、GPU 显存基线和嘴型观感。
3. 在 Python CPU 上实现当前 DSP 的离线 WAV 与分块 PCM 对照；测持续流 real-time factor、第一批帧时间、队列高水位、输出时间戳偏差及并行运行向量化服务时的显存增量。
4. 冻结 audio feature、motion context、speech-only request/result 和 plan delivery schemas；确认 late OLV、打断、配置/Profile 切换的身份与失效规则。motion context 不得包含音频时钟，也不得作为 OLV 编译前置条件。
5. 若 CPU DSP 无法通过 §5.1 门槛，先暂停音频生产切换，报告瓶颈及实测差异；不得擅自引入模型或 GPU 运行时。其余 Adapter compiler 工作可单独进行，不能宣称音频迁移完成。

**完成条件：**基线记录、Python DSP 对照结果、完整调用点清单和协议草案都能由源码/测量复核；未完成时不删 TS 算法。

### Phase 1：音频特征服务

1. 建立 AudioAnalysisRuntime 与 CPU DSP 实现，先跑固定 WAV 文件和 32 kHz PCM chunk 的可重复边界输入，并对照当前 TS 特征轨。
2. 依 §5.3 接入 `_flush_segment` 和 `IncrementalOutputSession.append_audio`；确认分析与音频发送并行，取消和有界队列正确。
3. 实现 `output.audio_features` 的 Adapter 构造、TS parser、按身份存储和 feature status 处理。
4. Desktop 新增 `SpeechFeatureTrackRuntime`，按现有 PlaybackClock elapsed time 采样特征；同一批次不得创建独立 timer。
5. 先用真实 TTS 比较 Python 与 TS 基线的嘴型、同步和资源占用，再切完整音频和 OLV；切换后删除浏览器生产分析路径。

**验收：**完整文件和 OLV 都能以音频时间戳驱动嘴型；中断/断连清理正确；分析故障时音频、字幕、Turn 和 playback terminal 均正常；§5.1 延迟、队列和质量门槛通过。

### Phase 2：MotionPlanService 与输入上下文

1. 将 TS compiler stages 按 §6.1 分层移到 Python；优先建立统一 DTO、Profile context 和结果校验，再逐阶段端口。
2. 将当前 TS compiler 作为迁移期 oracle，只对固定 JSON fixtures 执行离线差异比对；不要给生产链路加 TS/Adapter 双编译切换开关。
3. 覆盖至少这些公共输入输出样本：单轴姿态、多轴关系图、表达强度下限、timed sequence、speech-only、performance curve、有/无连续性提示、非法轴或超限计划。
4. 实现 settings/Profile/catalog 快照和单向 `system.motion_runtime_context`，以已启动计划事实验证 governor 行为；不要增加 query/result 或音频时钟字段。
5. Web preview API 调用统一 MotionPlanService；UI 提交 raw intent/轴编辑值，不再生成或提交 `compiled_semantic_motion` 作为生产计划。

**验收：**八类 fixtures 的失败原因、Profile 身份、参数集合、关键帧和时长与现行 TS 在约定容差内；坏 Profile/非法轨迹被拒绝；目标模型的实际预览无明显行为退化。

### Phase 3：普通输出与延迟动作

1. 在 `OutputSegmentCoordinator._flush_segment` 对 motion intent 编译，输出 v7 parameter plan；仅当动作确认为 absent、音频存在且 voice-following Profile 可用时，才由 Adapter 生成 speech-only plan。明确区分 absent 和 failed/pending。
2. 将 `DeferredMotionDelivery` 注入同一 MotionPlanService，并保留原段身份、pending/failure/terminal 语义。
3. Adapter 侧编译异常只写入 motion failed reason；普通文本、音频缓存和 Turn 成功条件按现有契约工作。
4. 更新 Desktop inbound/session store 接收已编译 plan；移除 `motionStart.ts` 对这两条链的 semantic compilation。

**验收：**普通对话动作、无动作对话 speech-only、明确 failed/pending 动作、motion 迟到、打断/断连各走一条真实链路；不会出现 plan Profile mismatch 后仍执行。

### Phase 4：OLV、Pre-action、Idle 和 Preview

1. 在 `OutputSegmentCoordinator` 的增量动作入口对每个累计 motion prefix 调 MotionPlanService；`IncrementalOutputSession` 仍只负责 stream identity、revision、去重和 wire send，发送 v2 完整 parameter plan revision。revision 失败不得撤销已发音频。
2. OLV motion stream completed 且从未发布 plan 时，Desktop 只发一次 §7.1 speech-only request；Adapter 校验当前 writer/stream/Profile 后编译并返回 plan。请求超时或晚于本地 timeline 终态时丢弃 fallback，不触发 TS 编译。
3. Pre-action provider/fallback 通过统一 compiler 生成计划；保留现有 request expiry 和 pre-action cancel 生命周期。
4. 对 Phase 0 确认仍有活动 producer 的 `output.idle_motion` 先在 Adapter 编译；没有活动 producer 时记录为删除项，不加新 sender。
5. Web Motion Lab/tuning UI 提交原始 intent/轴编辑 DTO 给 Adapter；Adapter 编译后通过现有 desktop preview request 执行。
6. 对过期/离线 desktop/忙碌 preview 维持明确 rejection，不由 UI 本地偷偷编译绕过。

**验收：**OLV 最终 prefix 只追加且锚点不变；音频发送不等待 motion model/compiler；空 motion stream 的 speech-only request 恰好一次且可取消/过期；pre-action 取消后迟到结果不能启动；preview、tuning 保存的模型/Profile 身份一致。

### Phase 5：素材组合与环境动作策略

1. 把素材 recipe、allowed axes、seed、catalog 过滤和 parameter atom 选择迁入 `motion/material_composer.py`。
2. 用 Adapter 模型目录和注册动作路径读 `.motion3.json`；实现/复用曲线 parser，加入有界缓存。
3. 让现有 Feature Runtime 和 `OutputSegmentCoordinator` 在收到已选 recipe 后调用素材 composer + MotionPlanService，发 `output.ambient_action` 参数计划；recipe 选择仍由当前 AstrBot passive Provider/段落规则负责，不把语义决策复制到桌面。
4. 将 `AmbientActionScheduler` 的周期、冷却、候选来源/顺序等决策移入现有 Feature Runtime；不得新增 FeatureManager。
5. Desktop `AmbientActionDirector` 保留忙闲检查、expiry、重复动作拒绝、混合接纳和渐出；通过 `system.ambient_action_state` 报告必要生命周期事实，Adapter scheduler 不持有 playback ledger。

**验收：**纯本地 ambient、素材 ambient、用户对话开始时释放、模型/Profile 更换、动作过期、desktop 拒绝/完成都正确；Web 面板可控制既有 Adapter feature。

### Phase 6：删除 TS 计算实现并完成验收

1. 用 `rg` 搜索 `compileParameterMotionIntent`、`compileSemanticMotion`、`compileModelParameterPlan`、`prepareMaterialMotionAction`、`composeMaterialMotion`、`loadMaterialMotionCurves` 和 `AnalyserNode`，确认无生产调用。
2. 删除 `frontend/src/model-engine/compiler` 中编译实现和 `composer` 生产实现；仅把仍服务 Motion Lab 展示/快照的只读 DTO parser 移到非 compiler 的 types/diagnostics 模块。
3. 删除 `speechOnlyMotion.ts` 的前端构造与编译逻辑、lip-sync FFT/RMS/vowel 算法、`SpeechSignalRuntime` 中语音信号推导公式和只服务分析的 AnalyserNode 图。保留桌面侧“该段仍活跃、未被其他动作占用”的触发准入和 PlaybackTimeline 生命周期判断。
4. 更新 architecture/module diagram、当前状态、Adapter README 和协议文档；这些文档不得继续描述 TS compiler 为生产参考实现。
5. 确认 Adapter 部署只使用 `astrbot_plugin_ag99live_adapter/` 源码，并通过现有部署脚本同步运行目录；不要编辑生成部署副本。

**完成条件：**生产 TS 没有 motion compiler/composer 或 raw audio analyzer；Python 是唯一计划/特征生产者；TypeScript 只解析、校验、按时钟执行和渲染；全部阶段验收记录完整。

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
- 不把麦克风 ASR/VAD、输入 PCM、C++ Native Runtime 或废弃协议纳入本计划。C++ 不作为当前实现、行为基线、回退方案或本次验收对象。
- 不通过 Base64 上传/转发音频；不调用通用对话模型分析每个音频块；本次不新增神经网络、CUDA 推理依赖或远程音频分析服务。
- 不新增第二个 ambient timer manager、第二个 playback clock、第二个 profile/config store、TS/Adapter 长期双编译分支。

## 11. 6.2 SOL 执行清单

1. 先完成 Phase 0 的代码入口核对、当前 TS 基线记录和 Python CPU DSP 对照；列出特征偏差、延迟、CPU/内存占用及并行显存实测值。
2. 按 Phase 1 实现 AudioAnalysisRuntime、feature 协议、完整文件与 OLV 接入和 TS 按播放时钟采样。
3. 按 Phase 2 实现单一 MotionPlanService、编译 context 和固定 JSON 对照样本。
4. 依 Phase 3、4 将普通/延迟/OLV/Pre-action/Idle/Preview 全部切换到 Adapter 编译。
5. 依 Phase 5 迁移素材组合及 ambient policy，保留桌面实际执行与释放边界。
6. 最后执行 Phase 6 删除旧 TS 实现；用源码搜索证明没有未迁移入口。
7. 每阶段报告：修改文件、协议版本变化、定向验证结果、目标桌面实测数据、未完成项。遇到缺少真实 TTS/Live2D/目标电脑证据时明确标为未验收，不用大规模 mock 测试替代。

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
| Pre-action/Ambient | Adapter 生成计划；桌面只对真实运行状态做 admission/mix/release。Idle motion 按 Phase 0 producer 盘点结果处理 |
| Preview/tuning | UI 发送原始输入到 Adapter；Adapter 生成计划；桌面执行同一计划 |
| Profile/settings 更新 | 旧快照结果被丢弃；新计划只引用同一有效 model/Profile/settings revision |
| 连续动作交接 | governor 使用桌面最近启动计划提供的有界 hint；桌面仍独立执行 continuity handoff，motion context 不携带音频 elapsed/duration |

## 13. 源码索引

- Audio：`frontend/src/live2d/lipSyncTimelineSink.ts`、`frontend/src/live2d/WebSDK/src/speechsignalruntime.ts`、`frontend/src/live2d/WebSDK/src/activeparameterruntime.ts`、`frontend/src/playback-timeline/speechOutputRuntime.ts`、`frontend/src/app/conversationPlaybackAudioRuntime.ts`
- Audio Adapter：`astrbot_plugin_ag99live_adapter/runtime/output_segment_coordinator.py`、`runtime/incremental_output.py`、`services/media_service.py`、`protocol/binary_audio.py`
- Motion compiler/composer：`frontend/src/model-engine/compiler/`、`frontend/src/model-engine/composer/`、`frontend/src/model-engine/runtime/motionStart.ts`、`runtime/watchStreamedExpression.ts`、`ambient/ambientActionScheduler.ts`、`ambient/ambientActionDirector.ts`
- Motion Adapter：`astrbot_plugin_ag99live_adapter/motion/`、`live2d/scanner/motion_scan.py`、`live2d/scanner/scan.py`、`runtime/state.py`、`runtime/output_segment_coordinator.py`、`runtime/deferred_motion.py`、`runtime/incremental_output.py`、`runtime/pre_action.py`、`runtime/passive_behavior.py`
- Web preview：`astrbot_plugin_ag99live_adapter/web_control.py::preview_motion`、`platform_adapter.py::request_motion_preview`、`frontend/src/web-control/ControlPanelApp.vue`
- Protocol：`astrbot_plugin_ag99live_adapter/protocol/schema_manifest.json`、`protocol/schema_versions.py`、`frontend/src/types/protocolSchema.generated.ts`、`scripts/check_protocol_schema_manifest.py`
