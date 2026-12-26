# Adapter 桌面陪伴功能运行时架构

> 状态：已实现统一主动提交、可选模型判断和文本共读迁移。源码与控制页已更新，真实对话和桌宠播放待现场验收。
> 更新日期：2026-12-16
> 范围：`astrbot_plugin_ag99live_adapter`、AG99live Web 控制页、Stream Host 直播活动接口及 AstrBot Core 现有接口。

## 1. 目标

让 Adapter 可以持续增加工作陪伴、输入活动、休息提醒、昼夜与天气、媒体反馈等小型场景能力。每项能力都能独立配置和查看状态；适合人工控制的能力提供手动命令。

这不是第二套 AstrBot 插件系统，也不改变桌宠主应用和宿主的职责：

- AstrBot 继续拥有插件发现、Provider、会话、Persona、Memory、会话准入和 TTS。每个陪伴 Feature 自己决定是否发起表达。
- AG99live Adapter 负责桌面事实采集后的场景编排、运行状态、低频调度、手动命令，以及将陪伴消息送入现有对话链路。
- Electron/Native 负责桌面信号采集、Live2D/模型渲染、输入交互和实际播放。
- 独立领域继续由独立插件承载。游戏事件反应是独立插件；直播继续由 Stream Host 等现有模块负责。

## 2. 分层与所有权

```text
Web Control Page
  配置、启停状态、能力状态、手动命令
          |
          v
Adapter Feature Runtime (one per Platform instance)
  静态注册、生命周期、命令分发、功能事件与状态池
          |
          +--> Feature modules: focus, breaks, weather, media, ...
          |
          +--> Shared capabilities: Provider / ASR / TTS / Desktop / Clock
          |
          +--> Feature message sender -> existing input, Turn and output paths
```

### Feature Runtime

`FeatureRuntimeManager` 是每个 Adapter Platform 实例的生命周期 owner。它静态注册模块，并统一负责启动、停止、状态查询、受限命令分发和模块任务清理。

模块在源码中显式注册。第一阶段不做动态导入、外部目录发现、运行时安装、依赖解析或热卸载；这些能力会增加故障面，当前功能扩展不需要它们。

模块最小契约：

- `FeatureDescriptor`：稳定 ID、名称、用途、关联配置 section 和可用命令。
- `start(context)` / `stop()`：唯一生命周期入口。
- `status()`：返回 enabled、available、phase 和面向用户的原因。
- `execute(command_id, arguments)`：执行 Web/API 发来的有限命令并返回结果。
- `interrupt()`：响应对话接管等明确打断；模块没有可打断工作时为空操作。
- 通过 `FeatureContext` 访问事件总线、状态池和由模块 owner 管理的后台任务。
- 通过 `FeatureContext.subscribe_event()` 注册的订阅由 Manager 按模块生命周期解除；模块失败或停止后不遗留监听器。
- 模块被停止时，Manager 清理该 Platform scope 的短期事件和状态，避免重启后消费旧连接事实。

每个模块的失败隔离。某个模块启动失败时记录失败状态，不阻止其他模块启动；管理器停止时仍继续清理其余模块。

### 共享能力与业务模块

共享能力是模块可调用的 Adapter 服务，不是伪插件：

- AstrBot Provider Registry 与现有 Conversation、STT、TTS 接口。
- 桌面协议、Presence 和 screenshot broker。
- Feature Runtime 注入的统一消息发送能力。
- 系统时钟、时区、设置存储和桌面表现输出。

以下仍由当前会话链路持有，不因原子化而拆成独立 Feature：

- ASR 音频流、VAD、转写会话和取消。
- 普通对话、Persona 结果、TTS 与 Turn/Segment 输出。
- pre-action、独立动作和 performance curve 等正式回复阶段能力。
- 桌面截图/Presence 采集服务及 `desktop_state` 快照发布。

桌面变化比较和返回识别继续由 `astrbot_plugin_ag99_desktop_awareness` 负责。Adapter 提供图片/Presence 快照；不在 Feature Runtime 内复制检测器或 Observation Sensor。

## 3. 命令、事件、状态和流

模块之间不使用一个含混的“消息总线”承载所有数据。四类通道语义不同。

| 通道 | 用途 | 约束 | 例子 |
|---|---|---|---|
| 命令 | 人或模块要求立即执行并取得结果 | 有明确目标、命令 ID、参数和成功/拒绝结果；应支持幂等或忙碌拒绝 | 立即获取一次天气、开始/暂停专注、立即评估一次环境动作 |
| 事件 | 已经发生的一次性事实 | 包含来源、平台作用域、发生时间、过期时间、可指定的幂等事件 ID 和关联 ID；短时信号允许撤销或合并 | 开始输入、结束锁屏、音乐切歌、休息计时到期 |
| 状态池 | 当前仍成立的最新状态 | 以 `(platform_id, key)` 隔离，携带来源、修订号、更新时间和 TTL；只保留最新值，不当作历史 | 当前工作模式、用户最近活动时间、媒体播放状态、天气快照 |
| 流会话 | 需要连续数据和明确开始/结束/取消的交换 | 保留自己的 ID、背压、超时和终态 | ASR PCM 流、Provider 文本流、TTS 生成会话 |

高频或连续信号先聚合成状态，再在有意义的边界产生一次事件。不能把每个按键、鼠标移动、音频帧或状态刷新都变成事件或模型请求。

事件取消是协作式的：异步消费者在每次等待后、执行外部副作用前检查 `cancel_event` 和 `expired`。来源更新同一 `coalesce_key` 时，旧事件立即标记取消并由新事件替代；已经完成的副作用无法回滚。

状态 TTL 只表示信息新鲜度；事件 TTL 只限制事实还可被消费的时间。Feature 需要主动表达时，由功能本身决定是否发送消息；桌面感知插件继续按自己的职责使用 AG99 Personal Runtime。

## 4. 输出边界

### 本地表现

如触摸、输入反馈、休息提示的轻动作，优先使用桌面已有动作/表情/状态入口。它不创建对话 Turn，不生成假文本，不改变播放时钟。

### 陪伴消息

Feature 需要触发自然对话时，调用 `FeatureContext.send_message()` 提交一段固定文本和用途说明。Feature Runtime 在正文中统一补充来源功能、用途及“不是用户直接输入”的说明，再交给 TurnCoordinator；消息以普通文本输入进入现有 AstrBot 事件、会话、回复和桌宠播放链路，不增加消息 source 元数据或独立输出协议。

`send_message()` 是 `submit(FeatureCandidate)` 的普通消息入口。Manager 检查运行状态、有效期、静默、同一功能内的并发重复和可选冷却。天气变化与昼夜切换按各自的键冷却 5 分钟。普通消息进入 TurnCoordinator 的有界队列，日程提醒优先级为 10，其他默认 0；同级按提交顺序，不抢占正在接纳的消息。用户输入仍能打断桌宠。过期或已失效的消息出队时丢弃，断连清队列，离线不入队。

用户明确说“先闭嘴”“别打扰我”等短句时，本平台的主动消息静默 30 分钟，等待中的旧消息失效；“继续聊”“可以说话了”等短句可提前解除。仅匹配用户文字或语音转写，功能自己的消息和观众弹幕不能切换静默。静默不阻断用户正常聊天；期间主动提醒不积压补发，日程的上下文提示仍按自己的规则消费。自动共读保持位置，跳过模型判断和发言。

| `FeatureResult.status` | 语义与处置 |
|---|---|
| `queued` | 仅表示等待队列已接纳，不能用于确认播放或翻页。 |
| `suppressed` / `busy` | 静默、重复或当前无法占用输出。共读恢复之前的段落状态，忙碌后至少等待 10 秒再自动尝试。 |
| `played` | 共读需要匹配请求 `turn_id` 和有效 `delivery_turn_id`；只有已确认的回复才进入角色评论上下文。 |
| `silent` | 明确决定保持安静，不生成已说过的评论，可按节奏继续。 |
| `failed` / `rejected` / `unknown` | 共读停止自动推进；由用户手动处理，禁止自动重播。 |

调用方读取 `accepted` 判断是否被接纳，不能用结果对象的真值作判断。评论的 `accepted` 表示 Core 已领取本次输出，播放结论仍以 `status` 为准。

### 需要模型判断的能力

先用模块自己的规则筛选。确有语义判断需求时用 `FeatureContext.llm_judge(question, facts)`，按当前角色会话获取聊天 Provider，8 秒超时，只接受 JSON 布尔字段 `allow`。`Judgment.allow` 为 `True`、`False`、`None` 分别表示允许、明确保持安静、判断失败。由调用功能处理失败，Manager 不替所有功能统一决定是否说话。此判断不生成最终回复，不经 Observation。

输入采集、天气刷新、媒体状态更新和休息计时只执行规则逻辑，不各自直接调用 Provider；只有配置开启且规则达到触发条件时，才提交一条消息并沿用现有对话链路。缓存只用于可复用的确定性输入；不能复用带不同会话、用户或 Persona 上下文的生成结果。

## 5. 常见场景与接入准备

| 场景 | 数据来源与本地处理 | 主要通道 | 默认输出方式 | 建议优先级 |
|---|---|---|---|---|
| 输入活动反馈 | Electron 汇总最近输入/空闲状态，不采集按键内容；Adapter 维护最近活动状态 | 状态，输入开始/结束事件 | 本地视线、表情或短动作；长时间离开可形成一次事实 | 第一批 |
| 工作/专注陪伴 | 用户手动开始/暂停/结束，记录开始时间、目标时长、暂停和完成 | 命令 + 状态 + 生命周期事件 | 休息到期后按开关发送带来源说明的对话消息 | 第一批 |
| 休息提醒 | 依据活跃工作时长、暂停和用户活动重新计算 deadline；用户输入或模式变化会重置/延迟 | 定时任务 + 状态 + 到期事件 | 到期后按开关提交带来源说明的对话消息；本地轻动作待后续接入 | 第一批 |
| 锁屏、休眠和返回 | 沿用现有 Presence 状态及 `desktop_returned` 链路，不新建第二个 detector | 现有快照与 Observation | Core 主动策略决定 | 已有，优化衔接 |
| 昼夜与日程时段 | 时区、日期和可选位置；计算当地早晨/白天/夜晚等低频边界 | 状态 + 边界变化 | 本地待机氛围；按开关发送带来源说明的对话消息 | 第二批 |
| 天气与环境 | 和风天气 API 等外部数据源；低频刷新、缓存、过期和失败状态；位置由用户配置 | 定时刷新 + 状态 + 显著变化 | 显示/本地表现优先；显著变化按开关发送对话消息 | 第二批 |
| 音乐/媒体反馈 | Electron 通过 Windows SMTC 低频采集播放状态与可选曲目信息；Adapter 按 Feature Runtime 管理状态、稳定采样、冷却与消息提交 | `system.desktop_media_state` + Platform 状态池 + 低频变化处理 | 主动互动默认关闭；曲目变化和恢复播放可按用户开关提交普通对话消息 | 源码已实现，待现场验收 |
| 窗口/全屏/免打扰情境 | 桌面端只发送必要状态，不默认上传窗口标题或画面 | 状态 + 模式变化事件 | 调整本地打扰准入和角色表现 | 第二批 |
| 触摸、悬停、点击互动 | Electron 检测手势并节流；Adapter 选择受模型支持的表现模板 | 即时命令或低频事件 | 默认本地动作/视线，不请求 LLM | 第三批 |
| 天气、提醒和陪伴手动操作 | Web 页面发有限命令并显示即时结果；定时状态可被手动覆盖或暂停 | 命令 | 直接执行规则型动作；语义表达走 Core | 第一批基础能力 |
| 游戏事件反应 | 每款游戏 API/事件源差异大，维持独立 AstrBot 插件；可把已确认事实转成 Observation | 插件接口 | Core 策略与现有桌宠输出 | 独立项目 |
| 直播互动 | 继续使用 Stream Host 与桌面直播链路 | 独立模块接口 | 沿用现有直播职责 | 已有 |

后续候选还可以覆盖日历/日程、用户自定义提醒、会议状态、跨设备在场状态和本地习惯摘要。它们应先回答数据源、授权范围、状态有效期、实际消费者和失败行为，再决定是否值得作为模块加入。

明确不作为第一阶段的目标：多角色协同、第二套 Memory、Adapter 自己判断并生成主动聊天、任意窗口内容持续视觉分析、游戏通用抽象层，以及由 Live2D 模型能力不足掩盖的成长/养成系统。

## 6. Web 控制面板

控制面板分为两类入口：

- “系统设置”继续负责持久配置，配置 schema 与校验由 Adapter 后端提供。
- “陪伴功能”展示选中 Adapter 实例的模块状态、当前不可用原因和有限手动命令。

所有命令都带 `platform_id`、`feature_id` 和 `command_id`。界面只展示模块明确声明的命令；命令不可用时返回具体错误码，不伪造成功。

状态接口只公开管理所需信息，不把事件 payload、原始输入、桌面截图、Provider 原始回复或内部状态池整体暴露到页面。

## 7. 配置、作用域与生命周期

- Feature Manager、事件和状态池按 Adapter Platform 实例隔离。
- 现有插件配置仍由 AstrBot 插件配置持久化；桌面 canonical settings 仍按平台实例保存在 Adapter 现有配置树。
- `FeatureDescriptor.config_section` 关联当前后端 schema section；模块不能自行维护第二份配置文件。
- 模块可持有后台任务，但必须通过上下文登记任务并由 Manager 回收；连接断开、Platform 停止和模块关闭都要明确处理。ASR、Provider 等连续流会话仍由各自既有 owner 管理，Feature Runtime 不接管流会话协议、背压或结果终态。
- Web 修改公共插件配置后，要刷新所有受影响的 Platform runtime；不能只更新被选中的实例。
- 外部服务失败必须表现为 stale/unavailable 状态，保留上次有效快照并遵守 TTL；不得把默认值误报成新鲜天气/Presence。

## 8. 实施阶段

### 阶段 A：Feature Runtime 基础

已进入源码：

- 静态 `FeatureRuntimeManager`、模块 descriptor、状态和命令接口。
- 带平台作用域的短期事件总线和有界 TTL 状态池。
- Web 控制页功能状态与命令入口。
- 现有 `passive_behavior` 作为首个托管模块，支持状态展示和手动评估命令。

本阶段源码边界复核及静态验证已完成：

- 模块任务通过 FeatureContext 登记，并由对应 Platform 的 Manager 在停止时回收。
- 已登记任务意外失败时由 Manager 消费并记录异常，避免出现未取回任务异常。
- 中断通过模块契约显式传递；Web 命令参数在进入模块前完成有界 JSON 校验。
- 事件去重与合并按 Platform 作用域隔离；模块停止时解除事件订阅并清理作用域状态。
- 事件、状态及命令结果都限制深度、节点数和序列化大小。
- Web 命令面板显示未受理结果，不把 `accepted: false` 报成成功。
- 切换 Platform 后丢弃旧命令响应，避免旧状态覆盖当前页面。

阶段 A 静态验证包含 Ruff、Python 3.12 compileall、AstrBot 插件结构检查、Vue renderer 类型检查、控制页生产构建、版本与 YAML 一致性检查，以及双 Platform 同事件 ID 的 Feature Runtime 边界 smoke。阶段 B 验证状态记录在 `.ai/state.yaml`。完整测试套件未运行。

待真实运行验收及后续接入：

- 多 Platform、配置刷新、模块启动失败及断连清理的 AstrBot 运行验证。
- 真实 Provider 请求被手动触发、忙碌拒绝和用户打断。
- 休息到期消息的真实回复、忙碌排队和用户打断；桌面轻动作尚未接入。

### 阶段 B：本地状态与工作陪伴

已完成首个纵向切片：

- Presence 协议携带 `input_activity` 与聚合 `input_idle_seconds`，不记录按键、鼠标内容或窗口标题；旧桌面端不提供这些可选字段时，专注功能显示等待状态。
- Adapter 在 `focus_companion.enabled` 或原 Presence 采集启用时复用现有系统空闲采样；短期状态按 TTL 刷新，只有 activity 分类变化时才发布事件。
- `FocusBreakRuntime` 提供开始、暂停、恢复、结束专注，以及开始/结束/跳过休息命令。计时依据桌面输入活跃区间；输入空闲时暂停累计，休息时间按真实时间推进。
- Web 控制页仅在陪伴功能页面打开且浏览器标签可见时每 5 秒刷新状态；标签隐藏后停止刷新，重新显示时立即刷新。不增加 Electron 轮询器或 LLM 请求。
- 专注时长、休息时长和输入空闲阈值由 Adapter 插件配置 schema 提供。

工作与休息状态仍由控制台管理。启用 `focus_companion.proactive_enabled` 后，休息到期会通过 Feature Runtime 的统一消息入口提交，正文带来源及用途说明，并进入普通对话 Turn。Adapter 不直接调用 Provider，也不新建回复或播放协议。

待真实运行验收：系统输入空闲暂停与恢复、专注 deadline、休息自动结束、锁屏/断连与配置开关、旧版桌面端无可选活动字段时的等待状态。完整测试套件未运行。

### 阶段 C：环境与媒体

天气环境 Feature 已接入，昼夜环境由它统一维护：

- 使用配置位置的和风天气日预报接口获取当日日出日落，不再单独配置时区或固定白天/夜晚小时，也不再注册独立昼夜 Runtime。
- 太阳时刻数据按 API Host 与坐标缓存 12 小时；昼夜环境关闭时不请求日预报接口，日预报失败时保留同位置缓存并延后一小时再试。
- Feature State Pool 保存天气快照、当前昼夜状态与下一边界；昼夜状态只在日期、时段或太阳数据变化时更新。
- 日出或日落后的消息由 `weather.day_night_proactive_enabled` 控制；仅有状态刷新不会触发对话。

天气数据处理：

- 使用和风天气当前天气 API 与用户专属 API Host；认证支持 API Key 和 JWT Ed25519 凭据。
- API Host 限制在 `qweatherapi.com` 域名下，坐标限制为合法经纬度且最多两位小数。
- 刷新间隔为 10 至 30 分钟，默认 20 分钟；请求超时 10 秒，网络/服务端错误使用带抖动的指数退避，HTTP 429 尊重 `Retry-After` 并暂缓请求，其他 HTTP 4xx 暂停自动请求直到配置变化。手动刷新至少间隔 60 秒。
- Feature State Pool 保存最近有效快照，最长保留 35 分钟；超过所设刷新间隔显示为过期，短暂请求失败时继续展示仍在 TTL 内的旧数据。
- 只在天气现象、降水类型或温度显著变化时按开关提交陪伴消息；数据刷新本身不触发消息。
- API Key 和 JWT 私钥通过 Web 设置页只写入，不回显；空输入保留已保存的值。JWT 私钥使用多行密码样式输入。凭据仍按 AstrBot 插件配置文件保存，不代表静态加密存储。
- Web 状态单独显示并链接 QWeather，以及 API 响应提供的全部 attribution；数据字段缺失或为空时不以默认值冒充天气信息。

`weather.proactive_enabled` 与 `weather.day_night_proactive_enabled` 默认关闭。天气 Feature 同时维护当前天气和配置位置的当日日出日落；太阳时刻数据按位置缓存 12 小时，昼夜环境关闭时不请求日预报接口。开启后，显著天气变化或太阳时段切换由同一个 Feature 决定是否发送带来源说明的消息，发送后沿用普通输入、回复和 Live2D 表现链路。天气状态刷新本身不触发消息。陪伴功能页按 Feature 卡片折叠展示所属配置，并提供独立的主动对话测试按钮。媒体 Feature 已通过 Windows SMTC 接入状态池；曲目变化和恢复播放互动默认关闭。天气与媒体主动互动、队列忙碌、用户输入抢占及实际 Live2D 表现仍待现场验收。

### 阶段 D：桌面互动和外部集成

按 Live2D 模型实际可用动作能力实现触摸/悬停互动模板；游戏事件留给独立插件；复杂日历、游戏、音乐服务不塞进通用 Feature Runtime 核心。

### 文本共读：首个需要播放回执的陪伴功能

`text_co_reading` 在每个 Adapter 实例注册一次。Web「陪伴功能 → 文本共读 → 材料、阅读进度与评论」使用 `/reading/*`；进度订阅仅在展开并可见时建立。材料保存和命令用 `session_id + revision` 防止旧页面覆盖新进度。没有材料、暂停或手动阅读稳定后不轮询调度。自动阅读按段落停留、互动窗口、角色忙闲、可选的观众活动和判断开关决定是否提出评论。

1. 默认不要求直播。勾选观众限制后，自动阅读要求近 5 分钟有观众活动。Stream Host 提供匹配目标的观众活动、弹幕、待处理输入和上轮完成时间，同一目标的随机话题调度让路。直播插件不再读写材料、推进进度或提交评论。
2. 模型预判默认关闭；开启时只针对满足规则的自动评论额外判断一次。判断失败停在当前段。手动评论跳过预判，仍检查静默、段落与输出可用性。
3. 通过 `FeatureContext.submit()` 携带 `Commentary`，Adapter 调用 Core `submit_plugin_commentary()`。候选选择和可选预判只由 Feature 负责，Core 没有共读专用 Observation/Policy 分支。复用 Personal 会话准入、Persona 表达、动作、TTS 和播放终态。申请输出和创建播放 Turn 时再次检查身份、用户输入、暂停、翻页和过期。
4. 手动和自动评论确认播放后均留出 10 秒互动，再允许自动翻页；仅自动评论会让接下来两段安静阅读。记录中标为 `played` 但缺少请求或播放轮次的评论按未确认处理，不进入对话上下文。字幕服务只展示 Adapter 发布的 `ag99live_reading` 快照；OBS 展示回执不能代替桌宠播放回执，也不是开始阅读的前提。
5. 普通私有对话在共读运行时按请求补充标题、当前段、最多两段已读前文和最多三条已确认评论。暂停、结束或切换目标后停止注入。公开弹幕只在关联当前展示材料时获得标题和展示内容，不携带私人日程。没有另建 Memory，也没有把整篇原文写成用户消息。

**存储和恢复**：共读只读写 Adapter 的 `state/co-reading/<目标会话 SHA-256>/`。首次使用从空白状态开始，桌面使用无需 Stream Host。

- `progress.json` 保存当前材料、进度和展示密钥。首次保存生成地址，同一角色换材料沿用地址。使用 OBS 时请从控制台复制该地址。
- `comments.jsonl` 记录评论终态。读取时匹配阅读会话和材料版本；只有具备请求和播放标识的已播放评论才能用于当前阅读位置的上下文。通用提示词历史在生成摘要之前排除共读评论。Feature 为普通私聊、自动预判和评论表达选择当前位置及之前最近三条已确认评论，评论请求通过 `played_comments` 与原文分开传递。
- 运行中的共读重启后暂停；生成中的记录只有匹配终态才能恢复，否则为 `unknown`。保存结算失败时先点“重试保存”；切换角色 UID 后重载适配器。

## 9. 源码映射

| 现状 | 目标职责 |
|---|---|
| `runtime/passive_behavior.py` | 第一项被 Feature Runtime 管理的环境动作模块 |
| `runtime/desktop_capture.py`、`runtime/desktop_presence_capture.py` | 桌面采集能力；保持现有插件生命周期及协议职责 |
| `runtime/desktop_state.py` | Core SnapshotHub 的 `desktop_state` 唯一投影 |
| `runtime/state.py` | 正式对话和 Provider 当前配置；不作为所有 Feature 的无界共享字典 |
| `main.py` | AstrBot 插件 hook 与全局桌面采集生命周期 |
| `platform_adapter.py` | 单 Platform 组合根，创建 Feature Runtime 并负责关闭 |
| `web_control.py` | schema、校验、Feature 状态/命令 API |
| `features/contracts.py`、`features/manager.py` | 统一主动提交、判断接口、静默及结果契约 |
| `features/co_reading.py` | 材料、进度、自动节奏、评论回执、上下文和展示快照 |
| `frontend/src/web-control/ReadingPanel.vue` | 共读折叠卡片、材料预览、命令与进度订阅 |
| `frontend/src/web-control/FeaturesPanel.vue` | 功能运行状态和手动命令页面 |

Turn、Segment、Interaction Orchestrator、Transport、Provider 和 Motion 的现有 owner 不迁入 Feature Manager。

## 10. 验收

- 插件和每个 Adapter Platform 启停时，所有 Feature 任务按 owner 顺序关闭；单 Feature 异常不会阻止其他模块清理。
- 每个状态按 Platform 隔离并经过 TTL；旧连接事实不流入重连后的运行时。
- 重复事件不会重复触发；过期或已撤销的事件不会继续执行异步工作。
- Web 命令必须验证模块 ID、命令 ID、参数类型、实例身份和当前可用状态。
- 新功能的高频信号不会造成轮询风暴或逐次 Provider 请求；流式 ASR 的既有背压与取消规则保持不变。
- 普通主动消息带来源和用途；验证忙碌时日程优先、静默后旧消息不补发、用户可打断。
- 不启用直播时，保存三段材料，手动共读并追问“你刚才说的是什么意思”，核对当前段、已播放评论和后文隔离。暂停后再次提问，确认不再补入共读提示。
- 自动评论分别验证播放完成、明确安静、判断失败、生成中翻页、播放中打断和断连。未确认结果不能当作播放成功。关闭 OBS 后确认仍能按节奏阅读。
- 升级旧直播档后核对同一展示地址、段落位置、暂停状态和评论记录；开启直播后核验观众限制、相关弹幕、随机话题让路及结束后的恢复。
- Web 页面切换实例后不显示旧实例返回的延迟状态。
- 最终由用户在 AstrBot、桌面端、真实模型和 Live2D 环境验收效果。
