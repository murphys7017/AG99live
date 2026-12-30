# AG99live Adapter

此适配器由 murphys7017 随 AG99live 维护。语音、动作与中断协议和本仓库的桌面端配套。 [AG99live 项目](../README.md)

本 Adapter 自有代码按 MITNC-1.0 许可，见 [LICENSE](LICENSE)。模型素材和第三方组件仍遵循各自的许可条款。

AG99 插件 `astrbot_plugin_ag99live_adapter` 将 AG99 的对话、TTS 和动作结果接入 AG99live 桌面端。动作可由 Persona Effect 或独立 Provider 生成。当前产品版本为 **AG99live 1.0.0**，协议版本以 `protocol/schema_manifest.json` 为准。Adapter 和桌面端按同一产品版本配套发布。

## 职责

- 接收文本、流式麦克风、图片和平台事件输入，并提交到 AG99 的正常对话流程。
- 收集一条逻辑消息的文本、TTS、动作和媒体，提交原子 `output.segment` 消息，其 Payload Schema 为 `output.segment.v8`。
- 校验 `ag99live.motion`，提供模型扫描、profile、动作资源和媒体的本机服务。
- 管理 Turn、段、取消、Motion Lab 记录与连接清理。

MotionPlanService 在 Adapter 中把语义动作编译为带 Profile 身份的参数计划；桌面复核并执行计划。Adapter 不创建桌面播放时钟、不判断动作已播放，也不代替桌面做运行时准入和释放。

## 文本共读

进入 Web 控制台「陪伴功能 → 文本共读 → 材料、阅读进度与评论」，导入 UTF-8 TXT / Markdown 或粘贴原文，预览分段、保存后点击“开始”。可手动评论、翻页或开启自动共读。单机使用不需要直播插件或 OBS。自动评论前的模型判断默认关闭，开启后会额外请求当前聊天模型；实际表达仍由 Persona 和桌宠播放链路完成。

共读只使用 Adapter 自己保存的材料、进度和评论。首次使用请在控制台保存材料，并复制该角色的展示地址到 OBS。切换材料后地址不变。重载后共读暂停，未确认的评论不会自动重播或翻页。

## 运行接口

WebSocket 和静态资源 HTTP 服务绑定 `0.0.0.0`，以支持桌面端连接另一台局域网设备上的 Adapter。桌面端连接地址应填写运行 AstrBot 设备的实际 IP 和 WebSocket 端口，例如 `192.168.1.3:12396`：

| 服务 | 默认端口 | 作用 |
| --- | ---: | --- |
| WebSocket | `12396` | 输入、输出、控制、模型与系统消息。 |
| HTTP | `12397` | 已扫描模型、缓存音频、图片和允许的静态资源。 |
| 字幕 HTTP | `18765` | OBS 字幕和文本共读显示页；监听所有网卡。 |

字幕服务默认监听 `0.0.0.0:18765`。服务器部署时，客户端和 OBS 应使用 AstrBot 服务器的内网 IP，例如 `http://192.168.1.3:18765/subtitle/`；文本共读控制页会按当前访问控制台所用的主机名生成共读展示地址。确保服务器防火墙允许内网访问字幕端口。修改 `subtitle_port` 时，防火墙和访问地址也要使用对应端口；多个 Adapter 实例应使用不同端口。

打开 `/subtitle/editor` 可以直接调整普通字幕和文本共读的字号、最大宽度、最小高度，也可以继续编辑 CSS。尺寸设置保存在字幕服务数据目录中，服务重启后仍会保留。

端口由 AstrBot 平台启动配置的 `port` 和 `http_port` 设置。其他根配置包括 `speaker_name` 和 `auto_start_mic`，属于启动级设置。Adapter 运行设置统一在 AG99live Web 控制台编辑；AstrBot 插件配置文件由 Adapter 用作持久化，不再提供第二套插件设置表单。桌面运行设置也由 Adapter 保存每个桌宠实例的 canonical snapshot，Web 页面通过 broker 修改当前桌面端，客户端重连时自动重新应用同一份配置。

### 身份字段

AG99 的平台配置和插件的 `general` 配置使用的是两套身份，不能混为一个“用户 ID”：

- `olv_pet_adapter` 是固定的适配器类型，不是桌宠名称，也不是用户 ID。
- AG99 平台配置中的 `id`（界面可能标成“机器人名称”）是具体的**桌宠实例 ID**，例如 `aki`。它用于区分连接实例、作为平台路由键，并作为入站消息的 `self_id`；多个桌宠实例必须使用不同值。
- `general.client_uid` 是桌面端消息客户端的**会话/发送者 ID**，例如 `desktop-client`。它不是桌宠实例 ID，也不是 AG99 WebUI 登录用户账号。它属于 Adapter 运行设置，所有 Adapter 实例共用同一个值；当前不能为每个桌宠实例分别设置。
- `general.client_nickname` 是桌面端消息在 AG99 中显示的发送者名称。
- 平台配置的 `speaker_name` 是桌宠回复侧的说话人名称，不承担实例寻址或用户身份作用。

当前适配器实际读取的平台字段是 `id`、`enable`、`port`、`http_port`、`speaker_name` 和 `auto_start_mic`；旧配置中若仍看到 `host`、`debug_port` 或 `conf_name`，它们不会改变当前运行时行为。

## 动作路径

```text
AG99 Persona
  -> ag99live.motion
  -> Adapter 严格校验
  -> engine.motion_intent.v4
  -> Adapter MotionPlanService 编译 engine.parameter_plan.v3
  -> output.segment（schema: output.segment.v8）
  -> 前端校验身份、绑定播放时钟并执行计划或受控资源
```

动作生成依赖 AG99 Persona 扩展或兼容的 Persona 生命周期能力；官方 Core 不支持这些扩展时，Adapter 仍可转发对话和 TTS，但不生成动作。

桌面端按当前角色的语义轴和取值范围校验表情。Mk6 的多条轴以 50 为中性，每个角色的具体中性值以 `neutral` 为准。

### ARDY 身体动作预览（可选）

在 **系统设置 → 动作生成 → ARDY 身体动作验证** 保存设置，再到 **动作实验室 → ARDY 身体动作预览** 输入单行英文提示词，点击「生成并播放」。当前仅供手动验证，不改变下方 `independent_motion` 的选择，不调用 Persona 或 TTS。

| `ardy_motion` 字段 | 默认 | 用途 |
| --- | --- | --- |
| `enabled` | `false` | 允许手动生成。关闭时取消仍在处理的请求，已接纳的轨迹按桌面时钟收尾。 |
| `service_url` | 空 | 从 Adapter 可达的 `ws://主机:端口` 或 `wss://主机:端口`，无账号、查询串或自定义路径。直接连接 Windows 服务使用 `ws://`。 |
| `timeout_seconds` | `120` | 10–300 秒，包含连接、首次加载、生成和收包。桌面发送与等待回执另计，合计最多 3 秒。 |

模型目录、推理设备和 CLI 路径只在服务主机设置。Adapter 通过 `motion/ardy/` 接收并校验 Core27 窗口，再把头身动作整理成语义动作意图，交给标准 MotionPlanService 编译。正式对话只发送 `engine.parameter_plan.v3`；独立身体轨迹只保留给 Motion Lab 手动预览。详见[部署与故障定位](../docs/部署与运行.md#ardy)。

### 对话动作生成模式

Persona Effect 使用 `motion_steps` 编排带 `axis_values` 和 `ms` 的姿态，也可以用 `motion_resource_id` 选择完整动作资源。每段台词对应一个 1 到 8 步的毫秒数组。例如，下面的 Mk6 表情先移开视线，停留片刻，再看回来。

```json
[{"ms":140,"gaze_x":65},{"ms":300},{"ms":220,"gaze_x":50}]
```

每个 `ms` 是过渡到本步目标的时长。第一次出现的轴在该步开始时接管，之后省略该轴表示保持已有目标。只含 `ms` 的一步保留停顿。末步结束后，播放器用最多 120 毫秒把控制交回基础动作。整段只有停顿时沿用原来的表现。Adapter 按流中已经闭合的步骤校验并交付。播放期间追加的步骤沿用同一条台词的时钟，已过期的目标会跳过，Motion Lab 保留 Provider 原文和已接受的动作。

`independent_motion.enabled` 默认关闭。关闭时由 Persona Effect 为 Persona 回复段生成动作。开启后停用 Persona Effect，改由单独选择的聊天 Provider 为每个非空 `segments[].speech` 分别生成动作，并绑定到同索引的 TTS/输出段。独立动作没有整回复生成模式；旧配置中的 `per_speech_segment` 会在启动时清除，不再决定动作粒度。

输入预动作由 `pre_action.enabled` 控制，在有效转写到达后并行调用一个轻量 Provider，不等待主对话。`pre_action.provider_id` 默认使用 `ollama/qwen3:1.7b`，可以在 AG99live 控制台中替换为其他聊天 Provider；留空时回退到 `independent_motion.provider_id`。该 Provider 需要支持 `text_chat_stream()`；Adapter 校验输出并用 MotionPlanService 编译为 `engine.parameter_plan.v3`，桌面只做计划校验和执行。失败只会跳过预动作，不影响主回复、TTS 或正式动作。

动作 Provider 的通用流式响应最多收集 16,000 个字符。超限会关闭 Provider 流并跳过该段动作，保留核心文本和 TTS；Motion Lab 会记录 `provider_output_too_large` 或 `output_too_large` 失败原因。

`parallel` 控制非流式 Persona 结果中的逐段动作请求是并发还是串行；并发数由 `max_concurrency` 限制。独立动作 Provider 使用 `text_chat_stream()`。OLV Persona 段流开启且 Core 能力检查通过时，默认等当前 `speech` 段完成后再启动对应动作请求，确保模型看到真实段文本；`stream_preview_enabled` 默认关闭，开启后才会使用尚未完整生成 speech 的提前预览模式。每段使用同一绝对时限约束上下文准备和 Provider 请求。Provider 不支持聊天流、请求超时或失败时，该段跳过动作并保留失败原因，核心文本/TTS 继续。TTS 身份到达后 Adapter 按 `turn_id`、`persona_result_id` 和分段索引绑定动作；支持段级物料化时，Core 最多并发准备 2 段语音，每段只等待对应动作 Future，按序提交并 flush 原子 `output.segment`，首段不等待其余段的动作。Persona 段流未启用或能力检查未通过时，不请求增量动作，继续使用 Core 的普通 Persona 输出流程。段索引决定对应关系，Provider 的返回先后不决定播放顺序。

动作 Provider 统一使用角色参数说明书，返回每步带 `ms` 的数组。Adapter 不再根据权重或独立时长字段猜测动作时间；动作步骤的时间顺序和持续时间直接来自当前模型输出。

`speech_ms_per_han_char` 在 Web 控制台「独立 Live2D 动作生成」中设置，默认 213 毫秒/汉字，可填 1 到 2000 的整数。每段台词的汉字数乘以此值，作为 `segment.estimated_speech_ms` 发给使用毫秒数组的通用动作模型。标点、数字和英文字母不计入；没有汉字的段省略该字段。估值可以超过 15 秒，动作仍可提前收势。保存后从下一次动作请求起生效，MiniMax 继续按自己的语速设置合成。

`history_turns` 控制附带的最近纯文本对话轮数（默认 6，范围 0–20）。动作 Provider 不接收图片、截图上下文说明、工具消息或 memory slot；主回复模型的图片输入不受影响。每段动作输入包含当前用户文本以及该段的 `speech`、`actions`、`tendency`；历史仅通过上述有界的纯文本对话轮次提供，不额外检索或注入记忆。提示词会为每个可用轴说明 `id`、控制部位、语义分组、控制角色、取值范围、neutral 中性值、增减方向和使用备注。模型按这些具体轴值输出动作，不把轴值改写成离散等级；省略轴表示本段不控制它，同一步可以同时改变多个轴。明确情绪且存在两个及以上互补的可用面部轴时优先组合至少两个，头部、肩部和身体轴补充姿态、重心或舞台强调。情绪强度按最高 tendency 分值派生为 0 中性、1–5 一级、6–7 二级、8–10 三级，主要/配合表情轴的行程分别为 35%/25%、65%/45%、90%/65%，行程从各轴的 neutral 计算到对应语义端点。左右轻摆仅作可选补充，不作强制要求。等级会作为 Adapter 编译元数据用于落实模型所选面部主轴和配合轴的最低行程，再由现有参数轨迹与混合器完成连续过渡。模型生成的动作 JSON 不增加等级字段。内置示例包括六次可见变化的完整讲述、简短确认、带方向的追问和从惊讶到高兴的变化。示例数量服从 few-shot 配置，匹配的已启用毫秒样本优先。最近 3 段的结束姿态用于动作衔接。`max_concurrency` 默认 4、最大 8；`segment_timeout_seconds` 默认 5 秒、最大 60 秒，0 表示不限制非流式单段请求。完整 Core 汇合仍受 30 秒上限约束。详细 WIRING 过程日志使用 DEBUG，分段生成摘要和最终投递保留 INFO，异常保留 WARN/ERROR。模型默认 Profile 与 Prompt 修改规范见[AI 动作生成与 Profile 编写指南](../.ai/action-generation-guide.md)。

当前 segment 的 `actions` 是明确动作意图，模型必须优先落实；`tendency` 和派生强度只影响情绪表情轴，不会取消或压低动作。Few-shot 示例按助手当前分段台词和 `actions` 选择，`tendency` 辅助匹配，用户文本只作次要上下文。已保存的参考样本仍保留在 Motion Lab，但只有显式启用且模型、Profile 修订、Profile 哈希和 `semantic_motion_transform.v7` 全部匹配时，才参与动作提示；历史输出姿态也只在当前模型和 Profile 修订一致时提供衔接参考。

### 情绪表情强度配置

情绪分数分界和三级主要/配合表情轴行程可在 AG99live 控制页“系统设置 > 情绪表情强度”调整。默认分界为 0 中性、1–5 一级、6–7 二级、8–10 三级，默认行程为 35%/25%、65%/45%、90%/65%。行程从各轴 neutral 计算到对应语义端点，不影响桌面端 ModelEngine 动作强度倍率。

### NeuroBrain 状态上下文

当同一 AstrBot 进程加载并启用 `astrbot_plugin_neurobrain` 时，独立动作路径直接通过无参数 `get_state()` 读取当前完整快照。读取不等待本轮情绪输入处理完成，不触发推理；模型在独立线程中持续演化。动作 prompt 中仅包含经过范围校验的当前 `emotion` 和 `behavior`。最近一次输入刺激 `last_tendency` 与内部步数 `step` 只保留在 NeuroBrain 快照和诊断侧，不作为动作模型的决策输入。模型未就绪时省略状态。AG99live 不直接连接 NeuroBrain WebSocket，也不提交刺激。

NeuroBrain 状态只是动作选择的辅助信号，不是动作命令；动作结果先通过现有校验和 `engine.motion_intent.v4` 进入 Adapter MotionPlanService，再以 `engine.parameter_plan.v3` 写入 `output.segment.v8`。该接入不改变段身份和播放时钟。

### OLV 后台被动动作实验链路

`passive_behavior.enabled` 默认关闭。开启后，OLV 桌宠 Adapter 自己维护一个异步后台任务；只有桌面端在线、没有活动 Turn 或正在采集/转写的语音输入、请求间隔和冷却条件都满足时，才读取 NeuroBrain 只读 API 的当前快照并调用所选 AstrBot Provider。每次后台决策（包括 Provider 返回 `none`）都会进入冷却，避免在没有动作时持续轮询。读取无需状态键或人格 ID。该链路不读取或写入聊天历史，不等待 Persona，也不参与普通回复、TTS 或用户消息处理。

昼夜时段切换、显著天气变化和专注休息到期可分别通过 `weather.day_night_proactive_enabled`、`weather.proactive_enabled` 和 `focus_companion.proactive_enabled` 发送到现有对话链路。昼夜状态使用天气默认位置的当日日出和日落时间，不再维护独立的固定小时模块；日出日落数据按位置缓存，昼夜环境关闭时不请求该接口。消息正文会说明来源功能、用途以及它不是用户直接输入；桌宠忙碌时进入有界等待队列，用户输入仍可打断当前轮并优先处理。各开关默认关闭，且对应功能本身也必须启用。陪伴功能页提供独立的“测试主动对话”按钮，用于验证同一条主动消息链路。高频输入活动仍只更新 Adapter 状态池；桌面变化和返回电脑继续由 `astrbot_plugin_ag99_desktop_awareness` 提交。

这些消息以普通文本用户消息进入对应 Adapter 会话的输入和历史链路，不需要配置 Personal Runtime Observation targets 或 Policy。来源说明只是消息正文的一部分，不增加 `source=system` 元数据；回复仍由现有 Persona、TTS 和桌宠播放链路处理。

后台 Provider 使用 AstrBot 的 `text_chat_stream()`。每次只输出 `none` 或白名单中的动作配方 ID。Adapter 校验结果后由 `AmbientMotionScheduler` 在本地组合并编译为 `engine.parameter_plan.v3`，再通过 `output.ambient_action` 发送，`turn_id=null`，不创建、占用或结束任何对话 Turn，也不发合成完成信号。

桌面只校验参数计划与模型/Profile 身份，并按原段身份执行。无 `turn_id` 的环境候选经过 `AmbientActionDirector` 实时准入和渐出释放；带 `turn_id` 的回复段素材动作与 `output.segment` 关联，由原段播放生命周期启动和释放。素材读取、曲线采样、组合与编译都在 Adapter 完成，Provider 不生成 Live2D 参数。过期、断线、前台忙碌或组合失败时不会进入桌面播放。

Ollama 原生 Provider 的后台请求使用 JSON Schema 约束决策结构。流结束时若没有合法决策，后台按现有失败策略延长请求间隔，并合并重复告警。

待机素材动作作为低优先级环境贡献进入 `AmbientActionDirector`。回复段素材动作按对应输出段的 turn/message 身份准备，在段实际开始时启动。音频段沿用该段播放时钟，并在段终态或切换时释放；没有音频时按参数计划自身时长运行。素材动作本身不占用对话 PlaybackTimeline 的动作 sink，而是作为参数贡献交给 ModelEngine，由 `ActiveParameterMixer` 与前景动作、口型等参数贡献统一混合，不调用正式动作计划的替换入口。动作实验室记录素材来源和生命周期；素材动作不进入聊天历史。前景动作、视线和口型按既有参数优先级处理，来源切换沿用参数混合器的连续交接。

PTT 采集开始、VAD 检测到开口以及新输入提交时会打断被动播放并取消在途生成；语音采集和转写期间暂停新的被动请求。

配置项包括 `provider_id`、`request_interval_ms`、`cooldown_ms`、`result_ttl_ms` 和 `timeout_seconds`。启用后请为 Provider 选择支持 AstrBot 流式输出的聊天模型；没有流式实现的 Provider 会记录失败并跳过，不会退回非流式请求。

Persona `segments[].speech` 是 TTS 文本分段，不是协议中的 speech cues。协议 slot 仍可承载可选 speech cues，但当前 Adapter 输出 `speech: absent`。详见[动作生成与 Persona 分段关联](../docs/01-架构与结构/07-动作生成与Persona分段关联.md)。

## 音频输入和取消

麦克风采集由 `input.audio_stream_start`、二进制 PCM16LE chunk 和 `input.audio_stream_end` 组成。后端用 `stream_id` 汇总、严格检查顺序，并根据 PTT 或 VAD 建立正式 Turn。持续收音的 `capture_turn_id` 只标识采集根，每段 VAD 语音使用 `<capture_turn_id>:vad:<n>` 子 Turn。

Adapter 对每条输入流设置 12 MiB PCM 总量上限和 120 秒生命周期上限。超限时立即清理 PTT/VAD/ASR 缓冲，通过既有 `control_error` 报告输入丢弃，并释放对应的采集上下文；这两个限制属于 Adapter 内部资源保护，不改变音频消息格式。

启用 `fast_asr` 后，Adapter 会增量识别 PTT 和 VAD 音频。在 AG99live Web 控制台的「流式语音识别」中填写识别服务器的 `主机:端口`，即可将 PCM16 音频送到该服务。每次发言使用独立连接，松键或 VAD 分段结束时刷出最后一段文字。地址留空时沿用本机的模型目录、推理后端和线程数设置。

服务器需要 Python 3.11 及以上、NumPy 和 sherpa-onnx。将插件的 `services/{__init__,asr_server,remote_asr,streaming_asr}.py` 放入服务器工作目录下的 `services/`，在该工作目录运行以下命令（地址和路径按部署环境替换）。服务启动时加载模型，默认监听端口为 6006，`--allow-client` 指定可连接的客户端 IP，可重复配置。

```sh
python -m services.asr_server --model-dir /path/to/zipformer-model --host SERVER_LAN_IP --allow-client ADAPTER_LAN_IP
```

原有 AstrBot STT 不参与普通语音输入；只有 Core 判定需要任务交接时，才使用同一 Turn 缓存的 PCM 复核，并将修订文本用于任务规划。音频复核缓存最多保留 8 段、每段 12 MiB，120 秒过期。此功能依赖 Core 提供 `_ag99live_handoff_asr_review` 回调。

`control.interrupt` 只停止目标 Turn。连接断开时，Adapter 请求停止全部在飞 AG99 event，再独立清理 Turn、段、曲线请求和身份映射；晚到输出不会重新进入播放。

## AG99 Web 控制台

启用插件后，在 AG99 WebUI 的插件详情页打开 **AG99live 控制台**，可以编辑 Adapter 配置、Live2D 语义轴 Profile 和动作调参样例，并管理当前 Adapter 的对话历史。页面通过 AG99 插件视图 bridge 访问受认证的插件 API，不单独启动 Web 服务。

**对话历史** 支持只读查看、新建、显式载入和确认删除。只读查看不会切换当前会话；新建或载入会话会改变桌宠后续聊天的上下文。API 检查会话所属的 Adapter 平台及 Client UID，不允许跨实例操作；新建的空会话也会保留在列表中。此功能直接复用 AG99 会话服务，不依赖桌面 WebSocket 在线，也不占用第二条连接。页面按需读取历史，会话和消息每页最多渲染 100 项。

麦克风、全局快捷键和 Spout/ESP32 等本机功能由桌面运行时执行，配置由 Adapter 统一保存，Web 页面经桌面设置 broker 读写。Electron 也支持从 Web 修改鼠标凝视参数与托盘使用的 WebUI 基址。历史管理、Profile 编辑和动作实验室均位于 Web 控制台；预览由当前连接的桌宠呈现。

Electron 托盘和桌宠右键的 **打开 Web 控制面板** 会在默认浏览器打开本插件页面。默认 WebUI 基址为 `http://127.0.0.1:6185/`；使用其他地址或反向代理时，在桌面 **本机工具 > 本机设置** 或已连接的 Web 本机配置中设置。登录继续由 AG99 管理。

## 开发

在仓库根目录执行：

```powershell
python -m pip install -r astrbot_plugin_ag99live_adapter/requirements.txt
python scripts/check_protocol_schema_manifest.py
```

如果只拿到了已经复制到 AG99 插件目录的本目录，则在该插件目录执行：

```powershell
python -m pip install -r requirements.txt
```

协议检查只比较 schema manifest 与生成的 TypeScript 文件。完整验证仍需在真实 AG99、TTS、Electron 和 Live2D 环境中检查段顺序、音频、口型、动作和完成回执。

完整源码仓库中的深入说明见[文档中心](https://github.com/murphys7017/AG99live/blob/main/docs/README.md)。

## 发布版安装

桌面端安装包从 [AG99live GitHub Releases](https://github.com/murphys7017/AG99live/releases) 获取。Adapter 不随桌面安装包嵌入，需要将本目录复制到 AG99 插件目录，并在 AG99 使用的 Python 环境中执行：

```powershell
python -m pip install -r astrbot_plugin_ag99live_adapter/requirements.txt
```

### 普通模式的后到动作

普通文件音频已就绪、同段动作仍在生成时，`output.segment.v8` 使用 `motion.state=pending` 先交付文本和完整音频；后续 `output.segment_motion` 使用相同 turn_id/message_id 交付一次终态动作槽位。它不复用 PCM 增量事件。后端在动作结果发送完成后才关闭 synth；断连/取消回收任务。桌面端将播放中的后到动作挂到原音频时间线，音频已经结束的过期动作显式失败，不重播声音。纯动作和音频合成失败继续按既有完整交付处理。两端须匹配 v8 manifest，旧桌面会在握手拒绝，升级后再重连。

OLV motion revision 使用 `olv.incremental_output.v2`，其 motion payload 是 Adapter MotionPlanService 编译后的累计 `engine.parameter_plan.v3`。桌面校验身份、Profile 与只追加前缀，然后绑定既有 Segment playback clock；它不对 OLV revision 执行语义编译。

## PMX 3D 模型资源

PMX 模型由 Adapter 所在服务器持有和提供，不能只放在 Electron 客户端本机。当前 3D 资源使用独立的 `pmx_models` 目录，不放入 `live2ds`：

```text
astrbot_plugin_ag99live_adapter/
└─ pmx_models/
   └─ 姬辰星-云篆/
      ├─ 姬辰星-云篆.pmx
      ├─ Tex/
      └─ ag99/
         ├─ 3d_profile.json
         └─ 3d_profile.override.json
```

在当前 Linux Adapter 部署中，目录通常是：

```text
/home/aki/apps/astrbot/data/plugins/astrbot_plugin_ag99live_adapter/pmx_models/
```

放置后，PMX 主文件会由 Adapter 的静态资源服务提供：

```text
http://<adapter-host>:<http-port>/pmx_models/姬辰星-云篆/姬辰星-云篆.pmx
```

纹理和 `Tex/` 等相对资源必须保留在同一个模型目录中。`ag99` 目录保存模型 Profile，不属于 PMX 文件本身，但需要随模型一起部署。模型目录由用户维护；Adapter 不会从 Electron 本机路径复制或上传模型，也不会把模型塞进 Live2D 扫描器。

如果服务器上的模型还没有 Profile，可以在插件目录执行：

```sh
python tools/build_pmx_profile.py pmx_models/姬辰星-云篆
```

脚本会扫描 PMX、纹理、骨骼、Morph、IK 和物理事实，并写入：

```text
pmx_models/姬辰星-云篆/ag99/3d_profile.json
```

这个文件是初步的 Generated Profile，默认保留 `requires_review=true`。复制已经人工确认过的 `3d_profile.override.json` 后，可以用下面的命令确认它已经成为可运行的 Resolved Profile：

```sh
python tools/build_pmx_profile.py pmx_models/姬辰星-云篆 --require-resolved
```

桌宠运行时会在同一模型 URL 后请求 `.profile.json`，例如：

```text
/pmx_models/姬辰星-云篆/姬辰星-云篆.pmx.profile.json
```

这个响应由 Adapter 根据当前 `Resolved Profile` 动态生成，只返回运行时需要的身份、
版本和已确认映射。Electron 直接使用这个响应，不从文件名推导 Profile ID，也不固定版本号。没有有效的 Resolved Profile 时，PMX 模型加载会报错。

Electron 中可以在“系统设置”→“模型选择与表现”→“当前模型类型”切换：

- `Live2D`：继续使用 Adapter 当前同步的 Live2D 模型和原有动作链路；
- `PMX 3D`：桌宠主窗口释放 Live2D 渲染器，改用 PMX 渲染器加载服务器模型。

选择 `PMX 3D` 后，模型路径默认是：

```text
/pmx_models/姬辰星-云篆/姬辰星-云篆.pmx
```

它会自动拼接 Adapter 握手时下发的 `http_base_url`。设置窗口和桌宠窗口通过本地持久化选择同步，不需要把 PMX 文件复制到 Electron 本机，也不需要重启 Electron。切回 `Live2D` 时，PMX 运行时释放；再次切回 `PMX 3D` 会重新加载模型。

如果出现 404 或纹理缺失，先确认 Adapter 服务器上的 `pmx_models/姬辰星-云篆/` 目录包含 PMX、`Tex/` 和 `ag99/`，并在部署新代码后重载 Adapter，使静态路由生效。

PMX 当前已接入本地待机：使用 Resolved Profile 中的 `root`、`pelvis`、`spine`、`head`
和 `blink` 映射驱动呼吸、轻微摆动和眨眼。对话、音频、语音输入和手动预览期间会暂停；
正式对话动作和 ARDY 身体动作仍按 3D 计划继续开发。


## 返回电脑后的主动互动

返回检测由 `astrbot_plugin_ag99_desktop_awareness` 负责。AG99live Adapter 的 `desktop_presence_capture` 只读取 Presence 并把结果写入 `desktop_state`，桌面感知插件订阅 Presence 快照后提交 `desktop_returned`。配置和事实准入位于独立插件中，Personal Policy、Persona、TTS 与 Live2D 输出继续由 AG99 Core 负责。

- 锁屏/休眠默认至少60秒；解锁或唤醒后，必须恢复实际输入操作。普通长时间无操作默认300秒，其恢复仅表述为“恢复操作”，不推断用户身体离开。
- 恢复候选默认确认3秒，期间需再次出现输入；仅自动唤醒或碰一下鼠标不会直接欢迎。15秒未确认就丢弃该候选。
- 同次返回只提交一次机会；独立机会冷却默认900秒，事实有效期仅30秒。现有安静时段、忙碌、预算及主动回复冷却继续生效，Policy仍可选择不说话或延后，过期不补播。
- 返回机会由确认后的 Presence 事件提交。来源关闭、客户端断连、插件停止或新的返回事件替换旧机会时，会撤销对应事实及相关工作；`desktop_returned` 也启用 Core 的 `cancel_on_user_input`，同一 Personal Runtime 收到真实用户输入时会撤销待处理或正在评估的对应事实。本次欢迎不自动追问用户为何未回应。
- 仅在启用且会话准入通过时读取系统空闲时长与锁屏/休眠状态，不读取按键内容、不截图、不分析桌面。检测状态在Electron主进程；启动/重连/配置变更先建立基线，旧返回事件不补发。

Presence 采集日志查看 Adapter 的 Presence 采样和 `desktop_state` 更新，事实提交日志查看桌面感知插件的 `desktop_returned` 结果，再检查 Personal Runtime Gate 与 Policy 日志。数学桌面变化观察是同一插件的独立来源。返回互动不等待画面观察间隔；Personal Runtime Gate 可因会话忙碌暂缓事实，同一 Personal Runtime 的真实用户输入会撤销待处理或正在评估的对应事实，事实仍受最多30秒的剩余有效期限制。

设计与真实验收步骤见 `docs/desktop-return-plan.md`。当前只有“策略决定是否通过普通语音/动作链路表达”；尚未新增独立的“只挥手、不说话”策略动作。

## 桌面变化观察

AG99live Web 控制台的 `desktop_observation.enabled` 只控制截图采集和 Core 状态发布。画面比较、变化阈值、事件有效期和 Observation 提交由 `astrbot_plugin_ag99_desktop_awareness` 配置。画面比较完全使用数学方法，不需要配置视觉模型，也不调用额外模型。

截图采集由 Adapter 按 `interval_seconds` 更新 Core 当前帧；采集器在功能启用、客户端连接且声明能力后按间隔运行，不会因对话活跃而暂停。桌面感知插件读取快照并建立基准，Personal Runtime 的 Gate 会在评估时检查会话忙碌状态。启动、重连和代际变化时首帧仅建立新基准，不比较旧连接的截图。

`desktop_changed` 的来源撤销信号由桌面感知插件管理：后续达到变化阈值的新事实会替换并撤销上一条，插件停止或连接失效时也会清理相关状态。该事实同时启用 Core 的 `cancel_on_user_input`；同一 Personal Runtime 收到真实用户输入时，Core 会撤销待处理或正在评估的对应事实。该行为不暂停截图采集，也不能撤回已发出的表达；事实仍受有效期限制。

仅关注大范围画面变化：将192×108的RGB画面分为144个12×12区域，分别计算结构相似度（SSIM）及平均颜色差。区域平均SSIM低于0.85且平均颜色差达到12/255时，才计入变化面积。变化区域占比达到桌面感知插件的 `changed_area_threshold_percent`（默认15%）便提交变化事实；这是分块面积估计，不是精确的变化像素比例。小通知、小弹窗、眨眼和轻微动作允许忽略；不识别文字、不分析桌面内容、不遮罩桌宠。Windows通知另作事件源，本功能不接入。

需要加载新版 Adapter 和桌面感知插件。前端截图协议及超时恢复无需因为语义观察插件重建。仅 Electron 声明采集能力后才请求截图，首帧建立基准不发事件。语义观察帧不写入聊天历史，也不进入消息介质缓存；明确的用户输入截图仍可由 `MediaService` 物化为消息输入临时文件。无大范围变化不提交事件。功能关闭、断连或卸载后停止比较。

桌面端截图操作有10秒截止，Adapter 截图 broker 最长等待12秒。观察截图超时后，桌面端暂停自动观察采集，直到前台截图成功或未被新请求取代的原生 IPC 晚到完成；晚到图片不复用。底层 Electron IPC 没有强制取消接口，超时只结束上层等待，不代表系统采集已取消。

事件有效期由桌面感知插件从当前帧附件剩余时间和事件 TTL 中取较小值。旧画面过期不发事件。已入队事件继续由 Core Inbox、撤销信号和 Policy 管理，关闭采集不撤回已经提交的事实。

变化事实通过桌面感知插件的 RuntimeObservationSensor 接入 Personal Policy；是否说话由 Core 决定，策略模型仍在本体设置。安静时段、冷却及预算继续生效，检测到变化不保证立即说话。真实识别准确率及主动语音/Live2D效果须配套加载后验收。

### 排查与性能

这条链路必须同时满足五个条件：Adapter 配置中的 `desktop_observation.enabled` 为 true、桌面端声明 `ag99live.desktop_observation.v2` 截图能力、桌面感知插件启用、当前会话在 `platform_settings.personal_runtime_observation_targets` 中、实际命中的 AstrBot 配置启用了 `personal_policy_enabled`。截图使用统一 AG99 二进制帧协议的类型 3，以最多 32 KiB 的 JPEG 分块传输；图片状态和 SnapshotHub 附件保留原始字节。前三个条件决定采集和事实生成，Personal Policy 关闭时事实会在策略入口结束，不会形成 Persona 主动表达。配置按 AstrBot 配置档命中，不要只检查 `data/cmd_config.json`。

建议按顺序查看日志：Adapter 的截图能力同步 → 桌面感知插件的比较/提交日志 → `Personal Runtime observation admitted` → `observation gate resolved` → `Personal Policy evaluation`。如果停在截图能力同步，检查 Adapter 和桌面端；如果 Gate 已 `evaluate` 但没有 Policy 日志，检查实际配置档的 `personal_policy_enabled` 和策略 Provider。

比较过程不调用模型，也不把截图发送给模型。每个连接串行保留一张基准图，分块比较在线程中执行；本机一次数学比较通常只需毫秒级时间。主要成本来自截图 IPC、配置/连接轮询和 Personal Policy 的模型调用，而不是 SSIM 计算。降低 `interval_seconds` 会增加截图 IPC 次数，降低 `changed_area_threshold_percent` 会增加事件和后续策略调用，应先用日志校准再调整。

设计与验收见仓库 `docs/desktop-observation-plan.md`。
