# 动作生成与 Persona 分段关联

本文说明 Adapter 当前的两种动作来源，以及独立 Provider 如何按 Persona speech 段生成动作并与 TTS 输出关联。配置字段以 `astrbot_plugin_ag99live_adapter/_conf_schema.json` 为准；钩子与生命周期以 Adapter 和配套 AG99 Core 的实际实现为准。

## 动作来源

| 配置 | 文本与动作来源 | 动作粒度 | 行为 |
| --- | --- | --- | --- |
| `independent_motion.enabled=false` | Persona 回复及 `ag99live.motion` Persona Effect | 每个 Persona 回复段 | 主 Persona 输出带结构化 Effect；Adapter 校验并将动作归到对应 Persona 段。此时才注册 AG99live 的 Persona Effect。 |
| `independent_motion.enabled=true` | Persona speech 段 + 独立动作 Provider | 每个非空 speech 段 | Persona Effect 路径关闭。Provider 对每段单独生成动作，并绑定到相同索引的 TTS/输出段。旧配置字段 `per_speech_segment` 已废弃，启动时清除，不再选择动作粒度。 |

`parallel` 只控制多个 speech 段的动作 Provider 请求是否并发，与 Persona 主回复模型是否并行无关。并发开启时由 `max_concurrency` 限制并发数（默认 4，最大 8）；关闭时动作请求串行运行。非流式 Persona 结果会在结果回调后启动逐段任务；OLV Persona 段流启用且 Core 能力检查通过时，每个 `segment_start` 到达后启动对应动作任务。后者与后续 speech 生成及 Core 管理的 TTS 合成重叠。`segment_timeout_seconds` 默认 5 秒、最大 60 秒；普通逐段请求使用该上限，流式请求还受 Core Turn 剩余预算约束。普通路径的最终动作汇合上限为 30 秒。

## 动作 Prompt 的人格与缓存边界（2026-10-25）

独立动作从当前 Interaction 已构建的 `persona.summary` 读取确定性人格投影；仅消费允许对模型公开的槽，不重新查询记忆、不调用人格摘要模型。该投影加入 system 的稳定参考段，动态动作示例和最近执行动作仍放在本次 user 请求。共享上下文在一轮内供各段复用，动作继续逐 segment 生成并进入既有参数混合链路。若当前事件没有已构建的人格槽，动作请求不编造角色资料。

## 逐段动作时序

Persona 同段 `actions` 表示可同时发生的动作。需要先后配合话语的动作应由 Persona
拆成不同 `segments`，如“左……”绑定左转头、“右……”绑定右转头；每段的心理想法与
情绪仍完整生成。结构校验只能检查字段，不保证模型正确理解分段语义。

Electron 按原段序播放，并等待本段语音和动作都进入终态后才开始下一段；不跳过
语音已结束但动作仍在执行的段。动作与 TTS 的生成、网络投递可以提前并行，准备完成
不意味着立即执行。无动作或动作明确失败的段仍按已有终态规则继续。

```mermaid
sequenceDiagram
    autonumber
    participant U as 用户
    participant A as AG99 Core / Persona
    participant H as Persona 结果钩子
    participant P as AG99live Adapter
    participant M as 独立动作 Provider
    participant T as Core TTS
    participant F as 输出物料化 finalizer
    participant O as OutputSegmentCoordinator
    participant UI as AG99live 前端

    U->>A: 输入，绑定 turn_id
    A->>A: Persona 生成结构化 segments[].speech
    A-->>H: Persona 结果 + persona_result_id
    H->>P: 读取分段，记录 (turn_id, persona_result_id, index)
    alt OLV Persona 段流已启用且 Core 能力可用
        H-)M: 每个 segment_start 到达时启动对应动作任务
    else 普通 Persona 结果
        H-)M: 结果到达后启动各非空段动作任务
    end
    A->>T: 按 Core 的 TTS 生命周期处理 speech 段
    T-->>P: TTS 状态/物料化身份：message_id、tts_request_id、index
    M-->>P: 按 index 返回动作 payload 或明确失败
    P->>P: 校验身份与索引，将动作绑定到对应 TTS 段
    P->>F: post-materialization finalizer 等待动作准备
    F-->>A: Persona 结果物料化完成
    A->>O: 发送已物料化的文本、TTS 与动作段
    O->>O: 按 turn_id + message_id 聚合，按 sequence 输出
    O-->>UI: output.segment (schema v7)
    opt 普通段的动作槽为 pending
        O-->>UI: output.segment_motion（同段一次终态）
    end
    UI->>UI: 播放音频、字幕、动作与口型
```

动作请求与 TTS 的启动可以重叠；在 OLV Persona 段流路径中，动作请求还能与后续 speech 段生成重叠。请求不必同时开始或按返回先后排序。`index` 是 Persona 结果内的稳定段序号，因此动作 Provider 的完成顺序不决定播放顺序。Core 仍拥有 TTS 合成和消息物料化；Adapter 不接管 TTS。

## 身份与汇合

- `turn_id` 隔离一次对话以及其动作任务的取消范围。
- `persona_result_id` 区分同一 Turn 内不同 Persona 结果/阶段，避免即时结果和最终结果串线。
- `persona_segment_index` 与 `persona_segment_count` 表示 Persona speech 段在该结果中的位置和总数。
- Core 的 TTS 回调再提供 `message_id`、`tts_request_id` 和父消息关联；Adapter 验证它们与 Turn、Persona 结果及索引一致后建立绑定。
- 输出协议中的 `message_id` 标识实际逻辑消息，`sequence` 决定 Turn 内播放顺序；前端 `segment_id` 和动作 `run_id` 是后续播放层身份，不替代上述关联键。

空 speech 段不请求动作，并在输出侧标记为不安排动作。非法、冲突或缺失身份不会猜测索引或绑定到“当前段”。

## 生命周期事实归属

跨层共享身份不代表共享状态所有权。每个组件只推进自己产生或负责的事实。

| 事实 | 权威来源或所有者 | Adapter 与前端的职责 |
| --- | --- | --- |
| 逻辑 Turn 与前端 Turn 映射 | AstrBot Core 建立逻辑 Turn；AG99live `TurnCoordinator` 管理前端 Turn 身份及两者映射。 | `InteractionOrchestrator` 管理 Adapter 活动事件、计时与运行终态；Persona Registry 以 Core Turn 身份管理 Persona 会话和注册任务。 |
| Persona result、segment 身份及内容 | Core hooks 提供身份和内容事实。 | `PersonaTurnSessionRegistry` 校验身份并保存关联索引与接收快照，不反向改写 Core 事实。 |
| 动作结果 | Persona Effect 的归一化路径，或独立 Provider generation task。 | Registry 通过段身份关联结果；Provider 结果经 `result_future` 交接，不复制成第二份可变结果状态。 |
| TTS 身份绑定 | Core TTS 物料化回调提供消息与请求身份。 | Registry 校验并保存 Persona 段与 TTS 消息的关联。 |
| M0/M1 输出 wire | `OutputSegmentCoordinator`。 | Adapter 负责物料化、排序、发送与记录发送结果。 |
| M2 OLV wire | `IncrementalOutputSession`。 | 平台事件提交结果事实，由 writer 管理 payload 去重、revision、暂存与终态。 |
| 播放与 Live2D 执行 | AG99live 前端 `PlaybackTimeline` 与 ModelEngine。 | Adapter 将收到的客户端回执作为观测，不从 Provider 完成或发送成功推断执行成功。 |
| Motion Lab 样本 | Raw-event recorder 追加原始事实；离线 reducer 生成可重建的样本投影。 | 样本投影用于诊断和审核，不作为运行时生命周期状态来源。 |

Turn、result 或 segment 终止后，各自的所有者清理注册任务和关联状态，并拒绝会改变终态的迟到事件。各协议的 wire 状态保持在其对应协调器内。

## 延迟、失败与取消

普通路径的逐段动作任务在完整 Persona 结果回调中启动，不等待 TTS 文本物料化；Core 的 TTS 继续自行合成，因此两项工作可以并行。OLV Persona 段流路径在 `segment_start` 到达后立即启动该段动作任务，并复用已登记的段级 deadline。TTS 请求身份到达后 Adapter 完成段级绑定。普通 Persona 结果物料化时，Core 调用 post-materialization finalizer 等待动作任务；Core 按段数、单段超时和并发配置计算等待时限，最多等待 30 秒。finalizer 返回的动作贡献随后参与 Persona 输出交付和 Adapter 原子段聚合。

独立 Provider 超时、返回空内容、JSON 解析失败或动作校验失败，只影响对应动作结果；分段文本和索引仍保留，段动作按明确失败状态处理，不会挪用其他段动作。Turn 中断会停止/丢弃该 Turn 的在飞生成任务，迟到结果不能重新绑定到后续 Turn。是否满足目标环境中的延迟和恢复体验仍需使用真实 Core、Provider、TTS 和桌面端验收。

延迟生成贡献先声明本段需要动作。finalizer 即使没有成功 payload，也返回按索引保存的
失败原因（`persona_motion_failure_reasons`）；输出协调器把当前段原因转换为
`motion_schedule_failed:<原因>`。finalizer 未完成或超时，没有返回结果时使用
`motion_finalization_incomplete`，不把“已安排但失败”伪装成 `absent`。空 speech 或
明确不安排动作仍使用 `absent`，失败段的文本与音频继续投递。

动作生成缺失的失败原因统一为 `motion_schedule_failed:<原因>`。Core 双输出的无索引 Plain
回声不再重复写入动作期望或动作失败状态；同一逻辑段的动作状态由带 Persona 索引的
TTS 投递负责。动作失败仍以 `motion.state=failed` 随文本、音频一起提交原子段，前端不播放
该段语义动作，但继续消费文本与音频。身份、段数冲突以及动作成功与失败相互覆盖仍被拒绝；
不会把失败伪装为默认动作成功。

AG99live 清理隐藏标记时按原 `segments[].speech` 逐段处理，并同时提供边界一致的
`persona_speech_segments`。Core 仅在逐段文本数量与最终整合文本完全匹配时接受改写；
贡献者须确保纯展示清理不改变动作语义，语义改变时重新生成对应动作。

## 与 speech cues 的区别

Persona `segments[].speech` 是回复文本和 TTS 的分段输入；它不是 WebSocket `output.segment.payload.speech` 中的 speech cues。协议仍定义可选 speech cues，但当前 Adapter 输出会把该 slot 写为 `absent`。不要把 Persona 分段存在误读成前端收到 speech cues，也不要以旧 `speech_cues` 字段是否存在判断分段动作是否工作。

## 排障观察点

优先按同一个 `turn_id` 检查 `persona_result_id`，再核对 `persona_segment_index/count`、TTS 的 `message_id/tts_request_id`、动作生成完成原因、finalizer 结果及最终输出的 `sequence`。缺少前端动作时，要区分未启用独立动作、该 speech 为空、Provider 未配置、生成/校验失败、身份绑定失败、Turn 已取消和前端动作编译失败。
