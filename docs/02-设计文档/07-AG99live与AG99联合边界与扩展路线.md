# AG99live 与 AG99 联合边界与扩展路线

> **状态：源码对照完成；产品定位与命名已确认，能力拆分顺序待定。**
>
> **C++ 边界更新：**本文中 Native/C++ 作为可选当前运行时、TS 对齐实现或迁移目标的描述均已过时。旧 C++ 不参与当前 TS/Electron 与 Python Adapter 的设计、兼容和验收；未来若重建 C++ 发布实现，另以稳定后的 TS/Adapter 契约制定方案。
>
> 本文是三份相关文档中的主文档：它记录两个仓库的真实职责、所有权边界和建议顺序。产品定位与名称归属见 [AG99 与 AG99live 产品定位与项目职责](11-产品定位与项目职责.md)；参考项目的抽象原则见 [参考项目与能力契约](08-参考项目与能力契约.md)，N.E.K.O 的产品功能见 [N.E.K.O 功能学习与 AG99live 边界扩展](06-N.E.K.O功能学习与AG99live边界扩展.md)。
>
> 本文中 “AG99” 指以桌面体验为中心的智能体主应用及其内部运行时；AstrBot 是上游来源。代码标识如 `astrbot` 包、`astrbot_plugin_` 前缀仍保留原样。

## 1. 结论先行

```text
AG99 = 以桌面端为重心的智能体主应用，内含宿主、模型和对话运行时
AG99live Adapter = AG99 与桌面身体之间的协议和业务能力层
AG99live Desktop = 播放、Live2D、音频和桌面 bridge 运行时
Native Runtime = 已停止作为当前路线维护的旧版 C++ 实现
```

AG99live 是身体项目的仓库名与产品名；AG99 的产品重心转向桌面端，AG99live 承担身体能力。此方向不代表主应用入口整合已经完成，也不要求另设 “AG99 Desktop” 项目名称。

下一阶段不应先把 Live2D 核心拆成大量动态插件，而应把已有边界收敛成可检查的 capability。第一阶段保持静态组合；AG99 已有宿主级插件机制，AG99live 不再复制第二个 PluginManager。

## 2. 两个仓库的真实职责

### 2.1 AG99：宿主边界

AG99 的实际链路是：

```text
PluginManager 加载 MyPlugin
  → Star 构造函数和初始化注册 hooks / Web API / platform adapter
  → PlatformManager 创建并持有 OLVPetPlatformAdapter 实例
  → PlatformManager 管理平台实例的 run / terminate 任务
```

这里有三套需要区分的清理机制：

- **Context owner sweep**：清理 Web API、interaction contributor、persona effect、runtime sensor 和注册任务等 Context 能力；
- **模块路径注册清理**：按 owner/module 清理事件 handler 和 platform adapter 类注册；
- **插件或 Platform 自己的 disposer**：取消插件自行创建的任务，并释放 Adapter、WebSocket、媒体、设备等实例资源。

插件重载时，Star 的注册项会被重建，平台适配器类注册会被注销；但已经由 PlatformManager 持有的运行中平台实例有自己的生命周期，不应被当作插件注册表事实。AG99live 的 `reconcile_control_platforms()` 正是为这个差异重新绑定控制页 registry。

### 2.2 AG99live Adapter：协议和业务组合根

`OLVPetPlatformAdapter` 当前持有：

```text
RuntimeState / SessionState / TurnIdentityMap
StaticResourceServer / MediaService / MessageFactory
ChatBuffer / ConversationHistoryBridge / FrontendSystemCommandHandler
WebSocketTransport / DesktopSettingsBroker / TurnCoordinator
```

它应继续负责实例级组合和所有权结算，但具体能力可以逐步通过静态 registry/provider 注入。Adapter 不应下沉成 Live2D 播放器，也不应复制 AG99 的 LLM 生命周期。

### 2.3 当前 TypeScript Desktop 与旧版 Native

TypeScript 的 `usePetDesktopRuntime` 是 Vue 进程内的组合根，负责组装 Adapter 连接、PlaybackTimeline、ModelEngine、音频、桌面设置和 desktop bridge。窗口对象和窗口管理属于 Electron main process，不由这个 composable 直接持有。

`runtime-core` 和 `render-core` 保留了旧版 Native 协议/运行时及渲染宿主源码。当前产品开发和验收只以 TypeScript Desktop + Python Adapter 为准，不要求两个运行时互通、共享协议或同时维护。未来若重建 C++ 发布端，应在 TS/Adapter 契约稳定后独立设计。

## 3. 所有权边界

| 状态或能力 | 唯一事实来源 | Adapter 可以做什么 | TypeScript Desktop（现行）可以做什么 |
| --- | --- | --- | --- |
| AG99 事件、LLM、TTS、会话历史 | AG99 | 提交输入、读取结果、桥接历史 | 不直接访问 AG99 内部对象 |
| 协议版本和消息身份 | `protocol/schema_manifest.json` 与生成类型 | 校验、规范化、构造 envelope | 解析并执行，不私自改写身份 |
| Turn/Segment 终态 | Adapter TurnCoordinator + 桌面回执 | 结算输出、取消和失败 | 发送播放完成和中断回执 |
| 动作语义和参数计划 | Adapter `MotionPlanService` 与当前 Profile/config 快照 | 编译并下发参数计划 | 校验身份与计划，管理播放时钟、准入和参数执行 |
| 播放时钟和 Timeline | 当前桌面运行时 | 不创建第二套播放时钟 | 管理音频、字幕、动作同步 |
| Live2D 模型和渲染资源 | TypeScript/Electron Live2D runtime | 提供扫描、Profile 和静态资源 | 加载、渲染、卸载和帧级状态 |
| Web 配置和插件 API | AG99 Context + AG99live Web API | 暴露受控查询和 action | 通过 bridge/broker 读写桌面拥有的设置 |
| 窗口、麦克风、Spout、ESP32 | Electron 主进程、preload 与桌面 bridge | 通过受控消息交互 | 持有窗口和设备句柄及其资源生命周期 |

出现新功能时，先回答“它写入哪个事实来源、由谁停止、由谁发送终态”，再决定放在哪个仓库。没有 owner 的共享状态不能成为插件接口。

## 4. 四个参考项目在联合架构中的位置

- **Spatiotemporal Composability / Cordis**：指导副作用、依赖、Context、Provider 和 disposer；不替代 AG99 生命周期。
- **DeepSeek Harness**：指导把 Turn、Segment、诊断和 Companion 决策做成事实事件，再投影到 UI 和快照；不把高频渲染帧写进日志。
- **N.E.K.O**：指导主动对话体验、场景模式、角色/表演包和受控工具；主动对话与记忆沿用 AG99 现有能力，AG99live 优化状态、上下文和 Live2D 表现衔接。
- **AG99 自身**：已经提供宿主级插件发现、owner、加载/卸载、准入和 Web API；AG99live 只需补业务 capability 契约。

## 5. AG99live 的候选 capability

| Capability ID | 所在位置 | 主要职责 |
| --- | --- | --- |
| `ag99live.protocol` | Adapter `protocol/` | envelope、二进制帧、版本和错误 |
| `ag99live.turn` | Adapter runtime | Turn/Segment 身份、输出聚合和终态 |
| `ag99live.media` | Adapter services | 音频、图片、缓存和资源 URL |
| `ag99live.motion` | Adapter + Desktop | 动作语义、profile、参数计划 |
| `ag99live.desktop.playback` | TypeScript Desktop | Timeline、音频、字幕、动作终态 |
| `ag99live.desktop.model` | TypeScript Desktop | 模型发现、加载和卸载 |
| `ag99live.scene` | Adapter + Desktop（候选） | 统一场景能力仍是目标。桌面截图和 Presence 已通过现有采集协议进入 Core `SnapshotHub`，桌面感知插件据此提交 `desktop_changed`、`desktop_returned`；触摸、桌面忙闲等场景尚未接入 |
| `ag99live.surface` | AG99 Web + Desktop bridge | snapshot、action 和最小权限 |

第一阶段这些 capability 都是静态导入。每个 capability 至少声明 ID、版本、依赖、启动/停止入口、输入输出、失败策略和诊断。

表中的 `ag99live.scene` 是目标设计占位，不是源码中已有的协议 capability。

## 6. 待设计的纵向切片：桌面主动性分层

主动表达策略由 AG99 负责；AG99live 发布桌面截图、Presence 状态和运行时播放事实。桌面仍接收 AG99 的主动输出：`send_by_session()` 建立桌面 Turn 并发送播放内容。Adapter 通过截图采集与 Presence 请求/结果协议取得桌面数据，由 `DesktopStateStore` 将带平台作用域的 `desktop_state` 快照和短期帧附件发布到 Core `SnapshotHub`。独立的 `astrbot_plugin_ag99_desktop_awareness` 订阅该快照，在插件内完成画面变化比较和返回事实识别，再通过受限 Runtime Observation Sensor 提交给 Personal Runtime。

AG99 的 `Context.register_runtime_observation_sensor()` 注册受限事实来源，返回的 `RuntimeObservationSensorHandle.submit()` 向现有 Personal Runtime Inbox 推送事实。桌面感知插件注册桌面变化和返回电脑两个 Sensor，并从 Core `SnapshotHub` 读取 AG99live 发布的帧和状态。`personal_action` 和 `proactive_output` 是被校验器拒绝的保留 kind，不能作为插件 Observation 提交。
桌面变化 Observation 只传递短期帧引用、修订号和连接代际；Personal 在构建支持视觉的策略请求时按当前 `SnapshotScope` 解析图片并放入本次 `ProviderRequest`，状态订阅、普通对话和历史记录都不直接携带原始截图。变化和返回事实都带有效期及撤销信号，桌面事实启用 Core 的 `cancel_on_user_input`；同一 Personal Runtime 收到真实用户输入时，Core 撤销待处理或正在评估的对应事实。Personal Runtime Gate 也会检查会话忙碌状态并暂缓事实；输入撤销不暂停截图采集，也不能撤回已发出的表达。

当前桌面→Adapter 已有文本/可选截图、麦克风流、打断与播放回执、设置和历史操作、Profile/动作调校及 Motion Lab 等消息。桌面变化和返回电脑已通过共享 `desktop_state` 快照及独立感知插件进入 Personal Runtime；仍未接入的是触摸互动、桌面忙闲等其他场景事实。因此以下仍是候选事件：

```text
pet_interaction
user_returned
desktop_busy_or_available
```

需要将主动性拆成两个不同决策：

1. **语义决策**：是否有值得表达的内容、说什么、是否进入长对话，仍由 AG99 的 Observation Inbox、Gate、Policy 和 Persona/Output 决定。
2. **本地时机/输出准入**：桌面端根据当前交互、播放、安静模式和窗口状态，决定主动表达此刻可直接呈现、短暂延后还是抑制。该层只判断“现在适不适合开口”，不决定表达内容或创建第二套主动策略；目前这层尚未定义或实现。
3. **事实传递**：已实现的桌面变化和返回事实沿 `AG99live → Core SnapshotHub → 桌面感知插件 → Runtime Observation Sensor` 流转。新增事实先确定由本地表现消费、发布到共享状态，还是作为离散 Observation 提交；只有现有边界无法承载且确有跨进程传输需要时才增加协议消息。高频帧、鼠标轨迹和连续设备状态不直接提交给 Policy。
4. **输出与收口**：获准的内容继续走现有 `send_by_session()`、`output.segment.v6`、PlaybackTimeline 和 Turn 终态；桌面本地准入需要能延后/抑制输出并保持终态正确，不应伪造播放成功。

时机层的实现位置仍待选择：可以从现有桌面 turn/playback 状态与本地状态机扩展，也可以独立成小型 Admission Policy；不应先假定需要新的 AG99 scheduler。

### Wake Scheduler 与 Heartbeat 是否能承接桌面场景

- `PersonalRuntimeWakeScheduler` 只负责按 deadline 唤醒已有的 retained Observation batch，以重评 defer、quiet-hours、cooldown 等延后事项；它不轮询桌面、不产生场景事实，也不负责本地即时输出准入。
- `PersonalHeartbeatSource` 默认关闭，默认间隔为 300 秒；它只针对配置的观察目标重评已有材料，空 Inbox 的 heartbeat 会被忽略。它不是桌面传感器。
- `personal_idle_initiation` 默认关闭，默认阈值 1800 秒，依据 AG99 记录的**会话用户活动时间**产生 `idle_initiation` Observation；它适用于聊天长期静默，不等于桌面用户离开/返回检测，也不能判断此刻是否适合语音输出。
- 因此这两个现成调度入口不能直接接管桌面场景。若需要长期桌面事实参与 AG99 决策，可由桌面端过滤后推送 Observation；本地即时开口准入仍需桌面端。

验收覆盖：不新增第二套语义主动策略；高频本地信号不触发 LLM；本地准入能在忙碌/播放/静音状态正确延迟或抑制；主动输出仍可打断并正确收口；Observation 只含必要、短小、经授权的事实。

## 7. 后续顺序

### Phase 0：确认三个边界

1. AG99 是宿主插件平台，AG99live 只做内部静态 capability registry；
2. TypeScript/Electron 与 Python Adapter 是现行实现；不维护旧 Native 的协议或行为对齐；
3. 动态第三方插件不是当前产品前置条件。

### Phase 1：建立内部契约

新增最小的 `CapabilityId`、`RuntimeContext`、typed event、`Effect/Disposer`、生命周期和结构化错误，不改变现有消息行为。优先覆盖 WebSocket、任务、timer、IPC、设备和缓存等副作用。

### Phase 2：明确主动表达的本地准入边界

现有桌面变化和返回事实的采集、快照发布、Sensor 提交及 Personal Policy 调用链已经明确。后续先确定本地输出准入与语义表达终态的边界，再针对触摸或桌面忙闲等具体场景确定事实来源和最小接入方式；不为已接通的事实重复设计协议或 Adapter Sensor。复用 AG99 主动对话、记忆和 Provider，不另建主动策略。MotionLab 继续作为诊断 surface。

### Phase 3：逐步拆分组合根

按风险迁移：

1. 将 Adapter 的静态服务组装改为 registry 输入，但保留顶层 owner；
2. 将 TurnCoordinator 的事实事件和投影拆开，保持现有回执顺序；
3. 将桌面 transport、domain port、snapshot projection 分开；
4. 将 Web 路由、system message 和入站分发改成静态 registry；
5. 统一 Adapter manifest 与 Python、TypeScript 生成类型的检查；旧 Native 不纳入该检查。

### Phase 4：按真实场景决定是否动态化

只有外部扩展确实需要时，才评估插件目录、enable/disable、热重载、进程化 provider 或第三方 UI surface。

## 8. 暂不做的事

- 不复制 AG99 的 PluginManager、ConversationManager、Provider Manager 或认证系统；
- 不增加第二条桌面 WebSocket 或第二个播放时钟；
- 不让 Adapter 生成第二套动作编译规则；
- 不把 N.E.K.O 的完整记忆服务、多 Avatar 平台、插件市场和电脑控制 Agent 作为 Live2D 扩展前置条件；
- 不因旧 C++ 代码存在而给 TS/Adapter 增加兼容层或并行运行约束。

## 9. 当前验收边界

本次源码对照已经确认：

- AG99 负责插件、平台实例、Provider、Conversation、Web API 和插件重载；
- AG99live Adapter 负责协议、Turn/Segment、媒体、桌面设置 broker 和控制页业务；
- 当前播放/渲染实现是 TypeScript Desktop；旧 C++ Native 不属于当前能力基线；
- 现有未提交的 Adapter 兼容改动和参考文档应保留。

仍需后续实现和真实运行验收：

- capability registry 的实际代码契约；
- 触摸互动、桌面忙闲等新增场景事实的来源、共享状态或 Observation 接入方式；
- 本地即时开口准入与 AG99 主动策略的行为边界及终态收口；
- 插件重载与存活平台实例之间的完整清理/重绑定行为；
- TS/Electron 与 Python Adapter 的目标环境真实端到端行为。
