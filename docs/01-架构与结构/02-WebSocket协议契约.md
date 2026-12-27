# WebSocket 协议契约

## 当前版本

协议总版本为 **`v2`**。各 Schema 的唯一清单位于 `astrbot_plugin_ag99live_adapter/protocol/schema_manifest.json`，并生成到 `frontend/src/types/protocolSchema.generated.ts`。本页只解释这些 Schema 在链路中的职责，不复制一份可独立演变的版本表。

改动这些版本时，必须同时通过：

```powershell
uv run --python 3.12 python scripts/check_protocol_schema_manifest.py
```

## 传输原则

- WebSocket 在解析边界校验协议版本、消息类型、信封基本字段和消息专属必填字段。前端要求 `timestamp` 为非空字符串；后端归一化入站消息时会为缺失的 `timestamp` 补当前 UTC 时间。`turn_id` 是否允许为 `null` 由消息类型决定。
- `system.server_info` 携带 Adapter 的 `product_version`，当前配套版本为 `1.0.0`。桌面端保留旧 Adapter 未发送该字段时的 `unknown` 兼容值。
- 对启用精确键校验的 payload 和 slot，未知字段会被拒绝；不能将这一行为概括为所有后端 payload 的未知字段一律拒绝。
- 完整文本/音频段通过 `type: output.segment` 一次提交，Payload 的 `schema_version` 为 `output.segment.v8`。可选 `ardy_body` slot 携带已结算的 ARDY 身体轨迹状态；普通模式仍使用既有 `motion` slot。若既有动作仍未完成，`motion.state=pending` 及同身份 `output.segment_motion` 终态更新仍按原契约工作。
- 模型和缓存媒体由 Adapter 的 HTTP 资源服务提供，桌面与 Adapter 可以分机运行。
- `protocol/binary_frame.py` 定义共用二进制信封：输入音频、输出音频、桌面图片分别使用类型 1、2、3。桌面观察的 JPEG 分片携带请求身份和顺序；图像字节不塞入 JSON 文本。完整文件音频仍可通过 URL 播放。
- `output.audio_features`（`ag99.audio_features.v1`）是与音频分离的特征序列，按 `turn_id/message_id` 核对。桌面依照本段播放时钟采样，不以网络到达时间推进口型。

## 消息类别

| 类别 | 方向 | 作用 |
| --- | --- | --- |
| `input.*` | 前端 -> Adapter | 文本、音频流、图片与用户交互控制。 |
| `output.*` | Adapter -> 前端 | 完整回复段、历史与可显示内容。 |
| `control.*` | 双向 | 连接、Turn 开始/结束、中断、模型同步与播放完成等生命周期信号。 |
| `system.*` | 双向 | 模型、profile、设置和动作实验室等系统资料。 |

## 桌面运行设置同步

桌面端在每次 WebSocket 连接建立时首先发送 `system.desktop_runtime_settings`，随后在设置变更时再次发送；`turn_id` 为 `null`，payload 必须包含布尔值 `persona_segment_stream_enabled`。Adapter 保存该连接的最新值，在构造 OLV 事件时决定是否请求 Persona 段流，并在断线时重置为关闭。设置写入后，同步消息先于桌面设置结果应答发送；普通文本及音频输入按同一 WebSocket 的顺序使用更新后的状态。

Adapter 在 `desktop_runtime_settings` 中保存该选项的 canonical 值，默认关闭；桌面端连接时应用它并继续上报当前能力。此同步不依赖 Web 控制页面是否打开，也不把桌面端 localStorage 当成配置来源。Core 的 Persona 段流总开关、逐 speech 段独立动作及能力检查仍参与准入。部署时需配套更新桌面端和 Adapter。

桌面端主动保存其他本机设置时使用独立的 `system.desktop_settings_update`，payload 为 `update_id`、`key` 和字符串 `value`。它不是 `system.desktop_settings_result` 的无请求变体；后者只用于响应 Adapter 发出的查询。Adapter 收到 update 后才更新 canonical snapshot，并按平台实例持久化。

Adapter 完成连接初始化期间的 canonical settings 回放后发送一次 `system.desktop_settings_sync_complete`，payload 为空对象。TS 客户端只有收到该事件后才将 `desktopSettingsSyncReady` 置为 true，并启动依赖本机配置的 Push-to-Talk、Bilibili Live 等功能；Native 通过同一批设置查询直接维护对应运行时。断线或重连会清除该状态。

## 原子输出段

`output.segment` 是完整回复的主交付单元，其 Payload Schema 为 `output.segment.v8`。它携带段归属和顺序，以及文本、音频状态、动作、speech cues 和需要的展示资料。Adapter 只在逻辑消息已满足可发送条件后提交该段；前端先严格解析全部 slot，再写入 SessionStore 并启动段任务。`motion.state=pending` 表示普通链路的音频/文本可先播放，Adapter 后续可用同一 `turn_id` 和 `message_id` 发送一次 `output.segment_motion`，补交动作终态。ARDY 对话模式则把已结算的 `ardy_body` slot 与文本、音频和面部计划一并提交，桌面预检通过后才释放该段；身体轨迹跟随同一音频时钟。两条路径不互相转换。

协议的可选 `speech` slot 表示前端表演用的 speech cues；当前 Adapter 构造 `output.segment` 时将其设为 `absent`。AstrBot Persona 的 `segments[].speech` 是上游文本/TTS 分段输入，由 Adapter 在后端用于逐段动作绑定，不会因此变成协议 speech cues。两者名称相近但契约和生命周期不同。

不允许把文本、动作和音频拆成互相猜测归属的多个独立事件。重复、晚到或不符合当前生命周期的段会被拒绝或稳定地忽略，不能把 WebSocket 处理器带入致命状态。

没有进行 TTS 物料化的纯文本或状态段，Core→Adapter 的进程内 extras 不发送 `audio_attachment`，该字段须与完整的 TTS 身份元数据一起使用。Adapter 根据无音频物料生成协议的 `audio: { state: "absent" }`。状态段仍占用已校验的 Persona 索引，并以独立物理消息 ID 交付，不能跳号或复用父消息 ID。

## 音频输入

音频采集会话由 `input.audio_stream_start`、连续二进制 PCM16LE chunk 和 `input.audio_stream_end` 组成。它们共享 capture 身份；后端按 `stream_id` 汇总并校验顺序、模式和结束状态。`dropped: true` 表示前端因积压主动放弃该段，后端不会再转写它。

按键说话以 `reason="ptt_release"` 结束当前流。持续收音由 VAD 从采集根派生正式对话 Turn；身份规则见[协议身份与顺序](../02-设计文档/03-协议身份与顺序.md)。

### PTT 截图与转写并行

开启发送截图时，松手即采集本轮图片，同时先发送 `input.audio_stream_seal`，payload 为 `stream_id`、`last_seq`、`capture_mode="ptt"`。Adapter 校验与 start 相同的 `turn_id`、最后序号和模式后，封闭 PCM 并启动一次后台 ASR；seal 本身不创建正式对话。seal 后继续发送 PCM 或重复 seal 会被拒绝。

截图完成后，前端仍通过 `input.audio_stream_end` 提交 `images` 和 `desktop_snapshot_requested`。Adapter 复用本流转写结果，图片和文本完整后才提交一次用户输入，不重跑 ASR，不沿用旧图。未请求截图的 PTT 直接在 end 转写；manual/auto 的 VAD 切分保持原样。

截图调用最多等待 10 秒，失败或超时沿用原来的无图输入行为，晚到图片不再进入其他轮。seal 后若 15 秒仍未收到 end，Adapter 取消转写、清理采集准备并报告输入错误；等待 end 期间收到中断或进入断线清理也取消该 seal 任务。end 接管后的转写跟随处理协程取消，不新增通用 WebSocket 并发处理。每个连接最多保留 4 个等待 end 的 seal 输入。丢弃或校验失败的 end 不会提交已启动的转写。

此路径由 manifest 的 `audio_input` 项（`olv.audio_input.v1`）协商，必须配套加载桌面端和 Adapter 并重连。新增 `audio_seal_sent` 桌面时点，与后端 `latency.transcription_started/ready`、桌面 `screenshot_end/audio_end_sent` 对照验证重叠；单独通过源码或静态检查不能证明真实首播收益。

## 输入阶段预动作

`output.pre_action` 是独立的可选动作消息，不创建正式 Turn、播放段、语音或回执。manifest 使用 `pre_action: olv.pre_action.v2`，需双端配套加载。信封 `turn_id` 是本次输入 ID（或 VAD 子输入 ID），payload 固定包含：

- `schema_version: "olv.pre_action.v2"` 与本次预动作的 `request_id`；`cancel` 必须复用对应 `ready` 请求的 ID；
- `action: "ready"` 时，`motion` 为 Adapter 使用当前 Profile 编译的 `engine.parameter_plan.v3`，`expires_at_epoch_ms` 为到期时刻；
- `action: "cancel"` 时，`motion` 与 `expires_at_epoch_ms` 均为 null。

桌面校验握手、当前连接最新输入/子输入、请求去重、到期时间及参数计划的模型/Profile 身份，再交给 ModelEngine 的 `pre_action` 来源入口执行；桌面不再编译该动作。Adapter 只接受一个动作 step、1–2 个合法语义轴值和短标签，不接受完整动作资源或多步动作。非法、取消或过期结果只影响预动作，不能终止核心对话。预动作不进入正式语音段的完成回执，正式动作开始后不得被迟到预动作抢占；同一输入被放弃/取消、历史切换、Profile 改变和断线都会清理该动作。

## 失败处理

协议层给出明确拒绝原因，不补字段、不重命名参数，也不生成默认动作。动作输入来自 Persona Effect 或独立动作 Provider，并统一校验为当前 V4 动作契约；协议不从对话文本标签解析动作。

`control.synth_finished` 关闭该 Turn 的输出队列，payload 必须包含布尔值 `success`，失败时必须带非空 `reason`。生成失败不会删除已经接受的原子段，也不会立刻把播放 Session 置为失败；这些段仍按原顺序播放。桌面在本地播放收口后发送 `control.playback_finished`，生成失败或本地播放失败时其 `success` 为 false。Adapter 保留生成失败原因，不能被客户端的成功回执覆盖，最终通过 `control.turn_finished` 返回失败。

本次契约要求配套更新 Adapter 与桌面客户端；旧的空 payload 不再是有效的 `synth_finished`。`output.segment.v8` 及其 `pending` 动作终态更新必须按 manifest 配套加载；它与 `olv.incremental_output.v2` 是不同的交付路径。

<a id="ardy"></a>

## ARDY 身体预览：两条独立连接

入口为插件页面 `POST control/motion-lab/ardy-preview`。请求携带 `platform_id`、`prompt` 和 `target`（`model_id/profile_id/revision/source_hash`）。Adapter 绑定当时的桌面连接，生成自己的 `request_id`。提示词限 512 字符、单行且非空，保留命令 `quit`、`exit` 不可用。

| 连接与消息 | 身份和含义 |
| --- | --- |
| Adapter → ARDY 服务，每次请求新建连接 | 使用 `ag99.ardy_motion_service.v1`，独立于桌面 v2。服务先回 `service.ready`（`motion_schema`、`service_session_id`、`next_start_frame`），忙时直接回 `service.error`。 |
| `motion.generate` → `motion.chunk` → `motion.completed` | 生成请求带 ID 和提示词。两条响应须匹配该 ID、服务 session 和本次窗口。`chunk` 内层是 `ardy.motion_chunk.v1`；完成包回显 `start_frame/frame_count`。生成失败为 `motion.failed`。 |
| Adapter → Electron，复用桌面连接 | `system.body_motion_preview` 使用 `turn_id=null`、`message_id=request_id`。payload 为 `expires_at_epoch_ms` 和 `track`。发送和接纳回执共用 3 秒预算，超时不重发。 |
| Electron → Adapter | `system.body_motion_preview_result` 的 payload 回显 `request_id` 和布尔 `ok`，失败时附 `error`。只接受当前预览的回执。页面得到 `ok/reason`，不等待轨迹播放完毕。 |

**服务窗口**：20 FPS、40 帧，`start_frame` 必须是非负的 40 的倍数。可从已经运行的服务会话中途接入，同一地址和 session 不允许倒退；不要求相邻请求间没有其他调用者。Adapter 验证 Core27 关节集合、数组长度、数值有限性和接触标记。服务在生成中失联或交付失败时丢弃有残留风险的 CLI，下次请求另起 session。

**桌面轨迹**：`engine.body_motion_track.v1` 带 `model_id/profile_id/profile_revision/profile_source_hash`、`source_schema/source_start_frame`、`fps/frame_count` 和 `channels`。每条通道为 `axis_id/parameter_id/weight/values`。只准入 Profile 许可的头身轴和有效绑定；参数不能重复，权重、值域和采样数须匹配。禁止在 `output.segment` 或 `output.segment_motion` 的 `motion` 槽塞入这类轨迹。

`motion.completed` 表示推理服务完成交付，`ok=true` 表示桌面接受启动。两者均不等价于播放完成。预览不发送 `control.playback_finished`，也不会创建对话。详见[预览链路](03-前后端动作链路结构.md#ardy)。

## 环境与素材动作计划

当前桌面输出使用 `output.ambient_action`，payload schema 为 `ag99.ambient_action.v1`。它携带 Adapter 已编译的 `engine.parameter_plan.v3`；桌面不再接收素材 recipe 后自行组合、读取 `.motion3.json` 曲线或编译语义动作。

- `turn_id=null` 表示环境候选。Adapter 提供唯一 `action_id`、绝对过期时间和参数计划；桌面校验计划身份、过期时间及当前音频/输入/会话状态后决定是否准入，不创建对话 Session 或播放回执。
- `turn_id` 非空表示回复段素材动作。`message_id` 与对应的 `output.segment` 一致；Adapter 先发送动作计划，再发送输出段。桌面按原段身份等待该段 PlaybackTimeline 起播，并在段终态、打断、回合取消或模型/Profile 切换时释放计划。
- `source` 为 `local` 或 `material_composition`。素材来源附带 `recipe_id`、`fragment_ids` 和 `atom_ids` 供诊断，不携带 `motion_steps` 或 Live2D 原始参数。
- `system.ambient_action_state` 回传桌面 context 和动作生命周期事实。Adapter 调度器据此安排下一候选，但不维护桌面播放 ledger，也不把状态回传当作动作执行命令。

`expires_at_epoch_ms` 用于拒绝过期候选。回复段动作仍以 `turn_id/message_id` 和段播放生命周期为准；桌面实际准入、参数融合和渐出释放继续由 `AmbientActionDirector` 与 `ActiveParameterMixer` 持有。

## 代码位置

- Schema 清单：`astrbot_plugin_ag99live_adapter/protocol/schema_manifest.json`
- 后端解析与消息：`astrbot_plugin_ag99live_adapter/protocol/`
- 前端类型与解析：`frontend/src/types/`、`frontend/src/adapter-connection/`
- 协议检查：`scripts/check_protocol_schema_manifest.py`
