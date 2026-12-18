# AG99live 插件架构审阅与优化路线

> **状态：阶段 1 静态盘点基本完成；阶段 2 的宿主依赖收口及前端/Electron/Python 定向清理已完成源码改造；Turn/Segment 真实链路核验仍待推进，最终运行验收待用户执行。**
>
> **更新日期：2026-12-18**
>
> AG99live 基线：`D:\GitHub\AG99live`，`main`，`a0a2a5f3`。
> 官方对照：`C:\Users\Administrator\Downloads\AstrBot\AstrBot`，`master`，
> `7164625377d7bb2f0386048b08461b68862fea55`，项目版本 `4.30.5`。
>
> 官方 checkout 仅作为版本对照；不要把官方 checkout、当前维护分支和 AG99live 生成部署目录混作同一源码。当前维护中的 AstrBot 工作区有未提交改动。AG99live 本轮代码已提交；字幕服务远程访问修改仍在工作区，未包含在本轮提交中。

### 文档职责

- 本文（21 号）维护当前审阅发现、实际进度、下一项工作和逐项验收要求。
- [15 号重构计划](15-Adapter-Orchestrator-Provider重构计划.md)维护长期目标、接口方向和架构不变量；除非架构结论改变，不因每个小提交反复改写。
- [06 号当前状态](../01-架构与结构/06-当前状态与验收边界.md)只记录已实际确认的运行状态和证据。静态检查、mock 测试、部署同步均不能写成真实运行通过。

### 当前进度快照

| 项目 | 状态 | 依据/限制 |
|---|---|---|
| 阶段 1：静态依赖与 owner 盘点 | 基本完成 | 本文已有宿主依赖清单和 Turn/Segment owner 表；真实取消、断连和多实例行为仍需运行核验 |
| 阶段 2：宿主依赖收口 | 已完成公开 API、媒体/配置路径、文本流能力和 pre-action Persona 投影收口；Memory 预热已移除 | `560fd92d` 使用公开 `MessageType` 并移除重复 TTS 类型检查；`d0961812` 改用 `StarTools.get_data_dir()`；`d633c41c` 将媒体临时路径移到 AstrBot adapter；`cdbb7610` 将文本流能力判断移到 ProviderRegistry；`21f15154` 从 AstrBot adapter 注入配置目录；`5abd05c6` 曾加入 Memory 预热，现按宿主职责边界移除；本轮将 Persona 解析与 Prompt 投影移到 AstrBot adapter |
| Turn 生命周期单一 owner | 源码改造完成，运行验收未完成 | `70fdf15e` 删除 `TurnCoordinator` 未挂接 Orchestrator 时的本地生命周期和协议备用实现；生产入口要求 `InteractionOrchestrator` |
| 旧 Motion Provider 通道清理 | 源码已移除 | 旧通道没有生产调用方；实际 Persona/独立/被动动作生成及 Turn 动作任务取消继续由 AG99live 动作域持有 |
| Electron Profile Editor 与 WebSocket 保存协议 | Editor 窗口已移除；旧保存协议本轮移除 | Web 控制页 Profile Editor 仍通过已认证 REST `/control/profile` 保存；Profile 校验、revision 检查、落盘与模型同步保留 |
| 会话历史职责 | 已收敛为只读 | Web 控制页保留会话列表、查看和刷新；Adapter 只读 AstrBot 会话记录，不创建、切换或删除会话 |
| Electron Action Lab 窗口与快照数据 | 已移除 | Motion Lab 与动作调校继续保留在 Web 控制页；Electron 不再携带 Action Lab 专用窗口、菜单和模型预览快照 |
| Motion Lab 事件更新 | 已切换为 SSE 推送 | Web 页面订阅时收一次快照，之后接收新事件；隐藏页面或离开页面时取消订阅，订阅队列有界并在溢出时重新同步 |
| 桌面设置页自动刷新 | 已改为缓存快照轮询 | 每 8 秒只读 Adapter broker 快照以发现连接状态变化；全量桌面查询保留给用户显式刷新，设置失败时仍核对实际值 |
| Web 调轴动作预览 | 已恢复 | Web 调整后的编译动作经已有预览协议送到桌面 ModelEngine；历史参数计划和动作意图仍使用原有入口 |
| 阶段 4：Turn/Segment 协作核验 | 静态 owner 已列出，真实链路待核验 | 不因状态字段或名称相似合并不同事实 |
| 阶段 5：组合根 factory | 暂缓，条件性工作 | 只有真实测试隔离、重复装配或生命周期问题能证明收益时才启动 |
| 运行验收 | 待用户执行 | 已提交改动经 post-commit 钩子部署；部署不等于 AstrBot 已重载或运行通过 |
| 自动化测试基线 | 本轮不作为架构决策依据 | 用户将自行执行实际测试；本轮以调用链审阅、类型检查、构建与源码静态检查验证改动，不运行完整测试套件 |

既往定向测试结果只代表当时源码状态，不作为本轮验证结果或运行验收证据。

## 结论

AG99live 已有值得保留的架构基础：协议使用独立 manifest 和 DTO；Provider 有中立契约；AstrBot Provider bridge、Provider registry、capability binding 和 Interaction Orchestrator 已进入源码；Turn/Segment、传输、动作领域和桌面运行状态也有独立模块。因此不需要推倒重来。

用户感受到的结构别扭，有源码证据支持。主要问题不是目录层数或单个文件长，而是 AstrBot 依赖散落在宿主 adapter 之外，中立请求仍能间接携带宿主对象，Turn/Segment 事实的协调职责横跨多个组件。已有重构计划承认这些边界仍在收敛，并要求先收窄依赖，再决定文件迁移。

**建议目标依赖方向**：

```text
AstrBot Plugin Entry / Host Adapter
        | 公开宿主 API、事件转换、路径与 Provider 绑定
        v
AG99live Application Composition
        | 组装服务和生命周期 owner
        v
Use Cases / Turn and Segment Coordination
        | 依赖中立 DTO、能力端口和唯一事实 owner
        +------> Protocol / Motion Domain
        +------> Transport / Storage / Media ports
```

这是逻辑依赖方向，不要求先搬目录、拆进程或更改对外协议。

官方源码对照显示，目标是可行的，但当前插件不是完整功能等价：官方公开了 Platform Adapter、Provider 等基础插件能力；AG99 的 interaction/prompt/reply-ready 扩展在该官方 checkout 中不存在。当前插件检测到缺失时会禁用增强交互，因此源码呈现的是“基础插件能力可用、增强能力降级”的设计，不是完整的官方运行验收结论。

## 范围与限制

本轮检查了插件源码、Electron/Web 前端调用链、AG99live 架构图和设计文档，以及用户提供的官方 AstrBot checkout。静态搜索统计出 13 个生产模块引用 `astrbot.core`；额外 5 个命中来自测试。

没有启动官方 AstrBot 或 AG99，没有真实验证插件加载、Platform 实例生命周期、Provider/TTS、桌面播放或 Live2D。本轮检查 MotionLab SSE 队列、桌面设置刷新调用链、Web 动作预览协议，以及 Electron 光标采样的用途；这不等同于逐符号审阅所有 Electron/Native 运行时。源码行数用于定位审阅热点，不直接证明冗余或应拆分。

官方对照仅代表该本地 checkout 的当前状态，不代表所有历史或未来官方版本。兼容范围还需由项目明确支持的最低/目标版本与 CI 矩阵定义。

## 当前架构资产

| 边界 | 当前实现 | 判断 |
|---|---|---|
| 协议 | `protocol/`、`schema_manifest.json`、parser/builder 和生成类型 | 稳定的跨进程边界，继续作为唯一 wire contract |
| Provider | `providers/contracts.py` 定义 Conversation、STT、TTS、Motion、Avatar Output 等 DTO/端口 | 有利于宿主替换，但请求上下文仍需去宿主化 |
| AstrBot Provider 适配 | `adapters/astrbot/provider_bridge.py`、`provider_registry.py`、`capabilities.py`、`lifecycle_bridge.py` | 已建立收敛方向，但不是所有宿主接触点都已迁入此目录 |
| 交互协调 | `runtime/interaction_orchestrator.py`、`turn_coordinator.py`、`output_segment_coordinator.py` | 有中立协调基础；协议分发、宿主事件回调及状态 owner 仍交错 |
| 动作领域 | `motion/`、`prompts/`、`live2d/` | 领域模块已分开，部分模块仍直接探测 AstrBot Provider API |
| 传输与服务 | `transport/`、`services/` | 组件已分开，若干 service 仍直接访问 AstrBot Core 或接收宿主 Context |
| 插件和平台入口 | `main.py`、`platform_adapter.py`、`platform_event.py` | 可作为宿主入口和组合根保留；需要区分框架接线与业务策略 |

现有[AG99live 与 AG99 联合边界](07-AG99live与AG99联合边界与扩展路线.md)已经确定 AG99 拥有宿主插件生命周期、会话和 Provider 管理，AG99live Adapter 拥有桌面协议与实例级运行状态，桌面端拥有播放和渲染。现有[Adapter-Orchestrator-Provider 计划](15-Adapter-Orchestrator-Provider重构计划.md)已经覆盖中立端口、组合根收窄和运行验收。本审阅补充当前实现差距，不替代既有目标。

## 官方 AstrBot 对照

官方 checkout 的 Git HEAD 为 `7164625377d7bb2f0386048b08461b68862fea55`，提交日期为 2026-12-17，`pyproject.toml` 版本为 `4.30.5`。

| 插件能力或依赖 | 官方源码状态 | 当前插件表现/影响 |
|---|---|---|
| `Platform`、`PlatformMetadata`、`register_platform_adapter` | 经 `astrbot.api.platform` 导出 | 可用公开 API 注册自定义 Platform Adapter |
| `AstrMessageEvent`、`Star`、`Context`、`filter` | 经 `astrbot.api` 子模块导出 | 基础插件与事件入口存在 |
| `Provider`、`STTProvider` | 经 `astrbot.api.provider` 导出 | 公开 Provider 类型可用于部分能力绑定 |
| `MessageSession`、`MessageType` | 官方 checkout 经 `astrbot.api.platform` 导出；当前维护分支只公开 `MessageType` | 两个模块已改用公开 `MessageType`；`MessageSession` 仍需从当前分支内部路径导入，不能只按官方 checkout 改写 |
| `TTSProvider` | 当前从 `astrbot.core.provider.provider` 导入，未由 `astrbot.api.provider` 导出 | 仍依赖内部类型；需核对 Context 公开 TTS 获取 API 是否足以删除 `isinstance` 绑定 |
| `register_persona_effect`、interaction result contributor、Prompt extension、reply-ready consumer 和 Persona segment hooks | 官方 checkout 中没有 AG99 使用的 `astrbot.core.interaction` API/类型 | `core_compatibility.py` 将增强能力判为不可用，注册入口返回失败并关闭 AG99live Persona Motion 等增强交互 |
| `astrbot.core.memory.*` | 官方 checkout 的 Memory 由 AstrBot Prompt `MemoryCollector` 和 Memory service 管理 | AG99live 不直接调用 Memory API；正式回复上下文由 AstrBot 自己收集。AG99live 的 `ConversationHistoryBridge` 只读取 AstrBot 会话记录供 Web 控制页查看，两者职责不同 |
| `get_astrbot_*_path` | 当前和官方 checkout 均提供公开 `StarTools.get_data_dir(plugin_name)`；临时目录和运行时配置路径仍使用内部 helper | 插件数据目录已改走 StarTools 公共 API，且保持原目录；通用临时媒体目录和配置目录仍待单独评估，不能将临时文件、用户数据和宿主配置目录互相替换 |
| `plugin_admission`、运行时 Observation sensor、AG99 专用 body reaction | AG99 扩展未出现在官方源码中 | 属于 AG99 专属能力；要么作为可选扩展降级，要么向官方提出通用公共接口 |

静态调用链 `main.py -> middleware.register_ag99live_interaction_contributors()` 在当前官方缺少完整 interaction contract 时会提前返回；body reaction dispatcher 在该分支不会被导入。由此不能断言“缺少 `astrbot.core.interaction` 就必然导致插件 import 失败”。正确结论是增强交互能力被禁用；实际插件能否加载仍需在官方 checkout 运行验收。

## 主要发现

### A1. AstrBot Core 依赖仍散落在宿主 adapter 之外

**风险：高。** 官方接口变动的影响范围越过命名清晰的适配目录。

13 个生产模块导入 `astrbot.core`，包括：

- 入口/兼容代码：`platform_adapter.py`、`platform_event.py`、`core_compatibility.py`、`adapters/astrbot/admission.py`、`adapters/astrbot/provider_registry.py`。
- 其他层：`middleware/body_reaction_dispatcher.py`、`middleware/interaction_motion/independent.py`、`motion/text_stream.py`、`runtime/pre_action.py`、`runtime/plugin_runtime.py`、`services/history_service.py`、`services/media_service.py`。

宿主专属 adapter 引用 Core 本身并不意外；问题在 `motion/text_stream.py`、`middleware/body_reaction_dispatcher.py`、service/runtime 等模块也直接使用宿主 API。`core_compatibility.py` 已有 feature probe，但目前不是所有调用点都经同一个 adapter 能力对象。

优先收口当前维护分支实际公开的替代 API。`MessageType` 已完成；`MessageSession` 在官方 checkout 有导出，但当前维护分支没有，暂不迁移。对 Core 私有 API，先区分 AG99 扩展契约、可选能力和可替代宿主服务，再决定归属；不能为了让静态扫描归零而改变宿主契约。

### A2. 当前官方版没有 AG99 的增强 interaction contract

**风险：高。** 插件源码可为官方版关闭增强能力，但不提供与 AG99 相同的 Persona/Motion 功能。

AG99 的 interaction/prompt API 不是当前官方版本的插件公共接口。插件通过 `supports_interaction_contributors()` 做整体能力判定；缺失时注册流程返回 `False`，并关闭 Persona Effect。官方插件目标应定义成两级能力：

1. 官方基础模式：Platform Adapter、普通事件/对话接入、可用的媒体与 Provider 能力。
2. AG99 增强模式：Persona Motion、Prompt extension、segment hooks、reply-ready 和 Observation 接入。

应把这两个模式作为明确产品契约和 CI 目标，而不是在 UI 或发布描述中笼统称为“兼容”。向上游提交宿主改动时，优先提出可服务多插件的一般 API，不要求官方接纳 AG99 特有产品决策。

### A3. 旧 Motion Provider 通道越过当前动作边界

**状态：源码已清理。** Provider 迁移阶段曾加入 `MotionRequest.context`、`AstrBotCapabilityBinding.generate_motion()` 和 Orchestrator Motion Provider 端口，但实际 Persona 动作生成始终由 `main.py`/`interaction_motion` 调用；旧端口没有生产生成调用方。其生命周期事件只写入调试日志和无生产读取者的 Turn 快照。

已移除旧 Motion Provider 请求/结果/事件契约、AstrBot 生成与取消回调、Orchestrator 订阅和 Motion 快照字段，以及对应生命周期发布桥。当前动作生成、结构化输出、被动行为和 Turn 任务取消仍保留在 AG99live 的动作运行时中。未来若出现独立运行时复用需求，再按实际调用者设计窄接口，不预留空通道。

### A4. Turn/Segment 协调事实横跨多个组件

**风险：高。** 取消、迟到结果、断连和终态需要同时理解多个 owner。

`InteractionOrchestrator` 管理 Turn/Segment 状态、终态结果、活动 event、计时和 sink tasks；`TurnCoordinator` 管理连接输入、AstrBot event 提交、语音及输出回执；`OutputSegmentCoordinator` 聚合输出；`platform_adapter.py` 负责组装并注入私有方法回调。文档已把部分事实标记给 Orchestrator，但调用和清理责任仍跨越上述组件。

建议先逐项确认 Turn 准入、活动宿主 event、provider event、段身份/序号、输出聚合、播放回执、取消任务和终态的唯一写入 owner，再一次只移动一类事实。以 `golden_event_sequences.py` 和现有协议事件次序核对迁移前后行为。

### A5. 入口与组合根工作量过密

**风险：中高。** 框架接线与应用策略混在一起，跨边界调整的定位成本高。

热点文件包括 `platform_adapter.py`（约 1,055 行）、`main.py`（约 1,549 行）、`runtime/turn_coordinator.py`（约 1,659 行）、`runtime/state.py`（约 1,406 行）、`platform_event.py`（约 1,690 行）、`web_control.py`（约 2,051 行）。这些数字仅用于定位审阅热点，不是拆分的充分理由。

源码显示 `platform_adapter.py` 同时是 AstrBot Platform 和实例组合根，创建 RuntimeState、服务、Transport、Provider bridge、Orchestrator 和 TurnCoordinator；`main.py` 同时注册插件能力、处理 Persona/TTS hooks、跟踪后台动作任务并清理任务；`web_control.py` 承担控制页路由和配置处理。

保留宿主入口和顶层生命周期 owner；把组件构造集中到按 Platform 实例创建的 assembly/factory。只有具备独立职责、输入输出、状态 owner 和生命周期的逻辑才抽成服务。

### A6. Provider 取消契约需要按真实宿主链路验证

**风险：中高。** 请求级取消接口与实际 Turn/event 取消不是同一条机制。

`AstrBotCapabilityBinding.cancel_tts()` 当前仅记录诊断日志；实际 TTS 停止通过 Turn/event 路径发生。旧 `cancel_motion()` 回调已随无人调用的 Motion Provider 通道移除。现行动作任务取消仍由 Orchestrator 到 TurnCoordinator 的 `active_event_motion_cancel` 注入路径处理，不等同于 Provider request-level cancellation。

建议明确区分请求取消与 Turn 级取消，之后在真实 AG99 和官方模式核对 TTS/Motion/STT 的中断、插件或 Platform terminate、断连和迟到回调；确认哪个 owner 终止请求、哪个 owner只接收取消通知。

### A7. 插件共享状态和 Platform 多实例作用域需确认

**风险：中。** Adapter 支持多个 Platform ID，插件 Context/config 以模块级单例持有。

`runtime/plugin_runtime.py` 模块级持有 plugin Context/config/config path 和按 Platform ID 区分的实例表。若宿主保证一个插件实例/Context/config 对应一个进程内单例，这一设计可成立；仍需验证插件 reload、多个 Platform 实例及启动/卸载次序的清理边界。

不建议现在把所有共享状态改成依赖注入。先从官方 Star/Platform 生命周期和 AG99 当前实例模型确认单例假设；若契约稳定则记录并验收，若不稳定再将插件配置 owner 与 Platform 实例状态拆开。

## 阶段 1 源码盘点

以下清单将“导入了 AstrBot Core”与“运行时必须依赖某个私有能力”区分开。它是静态调用点盘点，不代表这些路径已经在官方宿主完成运行验证。

### 宿主依赖清单

| 模块 | 依赖 API/用途 | 当前性质与影响 | 收口方向 |
|---|---|---|---|
| `core_compatibility.py` | `astrbot.core.interaction`、`astrbot.core.prompt` 能力探测 | AG99 增强交互的可选宿主扩展；缺失时关闭增强交互 | 保留显式 capability boundary；避免业务层直接导入这些类型 |
| `platform_adapter.py` | `StarTools.get_data_dir(plugin_name)` | 插件专属数据目录已使用公开 API，路径兼容性已静态核对；不要改动既有用户目录 | 保持现状；临时目录和配置路径分开评估 |
| `platform_event.py` | `InteractionExpressionError` | AG99 Core 阅读评论回调按此异常类型识别播放失败，是跨仓库宿主扩展契约 | 当前保留；任何替换都必须同步调整并验证 AG99 Core 调用方，不作为插件单方清理项 |
| `adapters/astrbot/admission.py` | `astrbot.core.plugin_admission` | 可选宿主接纳/准入扩展；缺失时不提供该扩展能力 | 保持在 AstrBot adapter，明确无该能力时的行为 |
| `adapters/astrbot/provider_registry.py` | 内部 `MessageSession`；`MessageType` 使用公开 API | 宿主的 TTS 获取方法本身校验并返回 TTS 类型；Adapter 的重复 `isinstance` 已移除。官方同步 getter 已标记待迁移，当前分支尚未提供异步 getter | `MessageSession` 等上游公开导出后再迁移；吸收异步 TTS getter 后再调整调用接口 |
| `middleware/body_reaction_dispatcher.py` | `astrbot.core.interaction.reply_ready` | 依赖 AG99 专属 reply-ready 生命周期 | 将宿主回调接线集中在 adapter；增强能力缺失时明确关闭 |
| `middleware/interaction_motion/independent.py` | `interaction.turn_state`、`interaction.context_builder` | 读取宿主 Turn deadline 和 persona prompt projection | 通过显式 Motion 请求 DTO/能力端口传入所需字段 |
| `motion/text_stream.py` | `astrbot.core.provider.supports_text_chat_stream` | Provider 流式能力探测 | 由 AstrBot Provider adapter 提供中立 capability，不让 Motion 层探测宿主 |
| `services/history_service.py` | 内部 `MessageSession`；`MessageType` 使用公开 API | 只读 AstrBot 会话记录并投影到 Web 历史页；不创建、切换或删除会话，也不读写 Memory/Prompt 上下文 | 保留只读桥接；`MessageSession` 暂留内部导入，待当前维护分支公开导出后再迁移 |
| `services/media_service.py` | 由 AstrBot adapter 注入临时目录 | MediaService 不再导入 AstrBot Core；保留既有路径根、Provider 可读范围和清理责任 | 源码依赖已收口；按阶段 0 验证真实媒体读写和清理 |
| `runtime/plugin_runtime.py` | 由 AstrBot adapter 注入配置目录 | 运行时模块不再导入 Core 或自行猜测配置目录；原文件路径和配置所有权保持不变 | 源码依赖已收口；按阶段 0 验证设置读写和重启读取 |
| `motion/text_stream.py` | 经 ProviderRegistry 查询流式 capability | Motion 层不再直接探测 AstrBot Core；不支持流式的 Provider 按既定语义明确失败 | 源码依赖已收口；核对实际 Provider 流式行为 |
| `runtime/pre_action.py` | 接收已投影的 Persona 核心文本 | AstrBot event、Persona resolver 与 Prompt builder 已迁至 `adapters/astrbot/pre_action_persona.py` | 源码依赖已收口；按阶段 0 验证 Persona 缺失、覆盖和取消场景 |

### Electron 与 Python 定向审阅（2026-12-17）

- **已清理：重复 Profile 写入路径。** Electron Profile Editor 专用窗口已删除后，残留的 `system.semantic_axis_profile_save` 仍从 WebSocket 进入 Python，并通过另一组回执更新桌面状态；实际仍在使用的 Web Profile Editor 走已认证 REST `/control/profile`。本轮删除旧消息的 parser、handler、builder、前端收发/回执 DTO 与无调用者的状态投影。REST 保存仍执行模型归属、payload、revision 和 Profile 校验，保存后仍广播模型同步。
- **已清理：历史写操作。** Web 历史页只读会话列表和消息；`ConversationHistoryBridge` 只查 AstrBot conversation manager。AG99live 不拥有 AstrBot 会话创建、切换、删除，也不拥有 Memory。
- **保留：Stream Host 集成。** `astrbot_plugin_ag99live_stream_host` 由 Web 控制路由读取字幕/流式状态，与 Adapter 协作构成不同模块；不能按“跨插件依赖”误判为越界功能。
- **待讨论：Electron IPC 调用方权限。** IPC sender 校验并未在所有 handler 上采用同一策略。此项影响 Electron 主进程权限边界，用户已暂缓选择优化方案；本轮没有改变授权行为。后续应按每个 renderer role 和所需能力建立映射，再单独审阅。
- **本轮未发现更多可直接删除的死功能。** `desktop:get-pet-cursor-target`、Spout、原生麦克风、ESP32 Display、桌面拖动/窗口控制均能追到实际调用点。文件体量、`fallback` 字样或跨模块引用本身不作为删除依据；其余候选须先确认产品用途和唯一 owner。

### Turn 与 Segment owner 表

| 事实/状态 | 当前权威 owner | 协作者或镜像 | 清理/终态边界 |
|---|---|---|---|
| 前端 Turn ID 与 AstrBot Turn ID 的映射 | 每个 Platform 实例的 `TurnIdentityMap` | `TurnCoordinator` 注册、绑定、解析 | Turn 终止或断连时由协调路径清理 |
| 当前输入 Turn 指针 | `SessionState.current_turn_id` | `TurnCoordinator` 更新；用于当前输入/忙闲判断 | Turn 终止后重置；它不是历史 Turn 注册表 |
| Turn 准入快照、活动 AstrBot event、计时和终态发布去重 | `InteractionOrchestrator` 的 lifecycle registry | `TurnCoordinator` 负责触发并提供宿主清理回调；生产入口要求 Orchestrator 已挂接 | Orchestrator 发布终态并通知清理回调；发送失败时回滚终态占位 |
| Provider Turn/Segment 生命周期观察 | `InteractionOrchestrator._turns` | Provider bridge 事件写入；`snapshot_turn()` 对外形成快照 | 这是诊断/查询投影；不能与 `terminal_results` 或线上的段发布形成第二权威 |
| 逻辑输出段聚合、顺序、最终发布、增量 writer、音频信用 | `OutputSegmentCoordinator` | 消费 Provider/Persona 输出；发布后向 Orchestrator 记录只读段快照 | Turn 终止/连接重置时关闭队列、writer 和 credit 并清理段状态 |
| Persona result、Persona segment 身份及其后台任务 | `PersonaTurnSessionRegistry`，由 `RuntimeState` 持有 | `main.py` hooks 与 `OutputSegmentCoordinator` 创建/引用结果及段身份 | Turn 取消/终止时取消任务并退休 session |
| 输入音频 stream、VAD、ASR session 和 partial transcript | `SpeechIngressService`，由每连接的 `TurnCoordinator` 持有 | `TurnCoordinator` 路由音频协议并映射 capture Turn/VAD Turn | seal/end/interrupt、捕获失败和连接关闭时由 SpeechIngress 清理 stream |
| 桌面真实播放时钟和播放 ledger | TypeScript 或 Native 桌面运行时 | Adapter 接收 `playback_finished` 等回执；段协调器管理发送队列和音频信用 | 桌面运行时产生播放终态；Adapter 不重建或接管播放时钟 |
| Platform 实例内组件装配与启动/关闭 | `OLVPetPlatformAdapter` | 创建 RuntimeState、TurnCoordinator、Provider bridge 和 Orchestrator | Platform 生命周期负责启动、断连和关闭；组件 factory 尚未抽出 |

**Owner 判断：** 当前生产路径中，Turn 终态的唯一发布闸门在 `InteractionOrchestrator`，最终输出段的唯一聚合/发布 owner 在 `OutputSegmentCoordinator`。`InteractionOrchestrator` 里的 Segment 状态是 Provider 生命周期快照；`PersonaTurnSessionRegistry` 的 Segment 是 Persona 结果内部身份；桌面播放 ledger 则是实际播放事实。这三种 Segment/播放状态用途不同，不能仅凭字段重名合并，也不能相互替代。

**已收敛：** 生产构造顺序确认 `TurnCoordinator` 在 transport 接收连接事件前挂接 `InteractionOrchestrator`。本轮移除了 `_local_*` 生命周期 stores、独立终态发布/等待/取消/计时代码和未挂接时的协议、输出段备用分支；协调器入口现在要求唯一 owner 已挂接。旧测试中专门构造无 Orchestrator runtime 并验证备用生命周期的用例已删除。真实 AstrBot + 桌面连接仍需按验收矩阵验证。

## 实施顺序

### 阶段 0：真实运行验收（待用户执行）

常规文本链路此前已有用户实际使用确认；最近的媒体、Provider 能力和配置路径改动仍需用户在 AG99 AstrBot 中重载并运行验收。本轮用户已明确要求先推进架构优化、由用户之后测试，因此该门槛不阻塞保持既有路径与协议行为的窄范围结构调整；任何涉及运行行为、用户数据位置或跨仓库契约的改动仍必须先暂停并报告，不能声称已验收。

在同一部署和桌面版本下记录：

1. 插件成功加载，Platform 启动、连接和停止无异常。
2. 一轮普通文本输入得到一个 Turn，文本输出和唯一终态正常。
3. 启用 TTS 与 Motion 的回复中，Segment 身份/顺序稳定，音频与动作正常收口。
4. 用户打断后，当前 Turn 终止，旧 Provider 的迟到结果不重新发布。
5. 断开桌面连接后，Orchestrator、TurnIdentityMap、SpeechIngress、媒体缓存等清理完成；重连后可开始新 Turn。
6. 插件数据目录仍为原路径，既有配置、缓存和文件可读写；不以新建空目录成功作为路径兼容通过。

**停止条件：** 出现无法从源码和已有契约确认行为保持不变、涉及配置/数据迁移、跨仓库 API 改动或运行时异常时，停止当前项并报告证据。不要用 mock 测试代替真实验收。常规路径行为保持不变的局部依赖方向整理可以继续，运行验收仍明确标记为待用户完成。

**证据记录模板：**

```text
日期/时区：
AG99 commit / AstrBot commit / 插件部署版本 / 桌面版本：
配置与 Provider：
场景：
输入 Turn ID / 输出 message_id 与 sequence：
观察到的协议事件与终态：
打断、迟到结果、断连和重连结果：
配置/数据目录实际路径及读写结果：
日志或截图位置：
结果：通过 / 失败 / 阻塞（原因）：
```

以上记录只有实际执行后才能写入 [06 号当前状态](../01-架构与结构/06-当前状态与验收边界.md)。

### 阶段 1：静态依赖与事实 owner 盘点（基本完成）

已盘点 `astrbot.core` 导入、宿主扩展能力和 Turn、Segment、Persona result、输入流、桌面播放、终态 owner。遇到新的重构项时，只更新与该项有关的调用链，不要求为追求“零 Core 导入”整体搬目录。

### 阶段 2：按单个调用点收敛宿主依赖

每次只处理一项，顺序如下。开始前先用 `rg` 查定义、全部调用点、现有测试和对应宿主 API；把“实际需要的数据/行为、当前 owner、缺失时行为、验证方式”写清楚。确认后再改一个窄边界并删除已无调用方的旧路径。

1. **临时媒体目录**：源码依赖已收口。AstrBot 临时目录由 `adapters/astrbot/paths.py` 解析，Platform 组合根注入 `MediaService.temp_dir`；MediaService 不再导入 AstrBot Core。路径根、文件名前缀、Provider 可读范围、图片信任根和既有回收责任保持不变。剩余验收：用户重载后验证输入图片可读、STT WAV 可供 Provider 读取、桌面快照保留/清理策略正常。
2. **运行时配置目录**：源码依赖已收口。AstrBot adapter 在插件初始化时解析配置目录并注入 `plugin_runtime`；模块不再导入 Core 或在 import 时解析默认目录。宿主注入的 `config_path` 仍优先，原默认文件名和目录不变；未提供任何路径时写入会明确失败，不会写到猜测位置。剩余验收：重载后检查配置加载、控制页/桌面设置写入及重启后的读取。
3. **文本流 capability probe**：源码依赖已收口。`ProviderRegistry` 通过 AstrBot adapter 调用 Core 的“是否覆写基类流式方法”检查；Motion、性能曲线、预动作和被动行为统一使用该能力。静态调用链保留流式、不支持和诊断路径；实际 Provider 行为待用户运行确认。
4. **Memory 与历史边界**：AG99live 不负责 Memory 查询、预热、写入或 Prompt 注入。普通文本和语音最终都通过 AstrBot `commit_event` 进入宿主处理；AstrBot 的 `MemoryCollector` 在正式 Prompt 上下文构建阶段读取 Memory。已移除仅用于采集期间提前调用 `get_prompt_snapshot` 的 `InputPreparation` 及其 AstrBot adapter。AG99live 的 `ConversationHistoryBridge` 只读 AstrBot 会话记录，供 Web 控制页浏览；不创建、切换或删除宿主会话。
5. **pre-action persona 解析**：源码边界已收口。`runtime/pre_action.py` 只接收投影后的角色核心文本；AstrBot event、Persona resolver 和 Prompt builder 留在 `adapters/astrbot/pre_action_persona.py`。未进入动作请求的 `persona_id`、`umo` 投影已删除。剩余验收：用户运行预动作成功、Persona 缺失、自定义角色核心覆盖及取消场景。
6. **`MessageSession`**：当前维护分支尚未公开该类型，即使官方 checkout 有导出也先保留内部导入。等上游更新进入维护分支后，单独迁移 `platform_adapter`、`provider_registry`、`history_service` 的调用并验证会话提交和历史读取。

阶段 2 明确保留的边界：

- `InteractionExpressionError` 是 AG99 Core 阅读评论回调的跨边界契约；插件单方不得改成自有异常。若要替换，先确定 Core 调用方的新契约，并把两个仓库作为一个变更整体验证。
- `reply_ready`、`plugin_admission`、AG99 interaction/prompt hooks、Observation sensor 和 body reaction 是 AG99 宿主扩展。官方不具备时应由能力探测明确降级；不要把它们伪装成官方公共 API。
- 不加入宽泛 `try/except ImportError`、`getattr` fallback、默认成功值或重复实现来隐藏 API 缺失。

**单项完成标准：** 调用方只依赖新边界；数据和异常语义保持不变；旧实现没有活跃调用方后删除；针对实际边界运行最小检查；无法在当前宿主满足契约时，停止并记录所需上游 API，不继续扩大改造。

### 阶段 3：移除无生产调用方的 Motion Provider 通道

**源码处理完成，运行验收待用户执行。** 本阶段确认旧 Motion Provider 生成接口没有生产调用者，生命周期事件也没有生产消费者，因此删除整条旧通道，不再为它设计 DTO 或保留兼容包装。具体包括中立 Motion 请求/结果/生命周期类型、AstrBot Provider bridge 与 capability 回调、Orchestrator Motion 端口/事件快照，以及 `main.py` 中只向该通道发布事件的接线。

动作领域仍由 AG99live 当前 Persona/独立动作/被动行为路径负责；Turn 拥有的动作后台任务仍由 Turn/event 清理路径取消。现有结构化 Motion 输出和桌面播放事实不变。此项不代表 Motion 子系统或 Motion 生成 Provider 被移除。

**完成标准：** 生产代码没有旧 Motion Provider/生命周期事件引用；当前动作生成、输出和 Turn 任务取消仍保留；文档不再把旧 Motion Provider 列为待完成目标。真实 AG99 + 桌面验收由用户重载后执行。

### 阶段 4：以四条真实调用链复核 Turn/Segment

不预先假设还存在第二套 lifecycle owner。每条链路先对照 owner 表画出现有调用顺序，再确认协议事件、身份、状态读写、任务取消和资源清理。仅在发现同一事实有两个可写 owner 时提出迁移。

1. **普通文本 Turn**：输入消息 → Turn identity/admission → AstrBot event → Provider 文本 → `OutputSegmentCoordinator` 聚合发布 → `InteractionOrchestrator` 唯一终态 → 桌面回执。核对一个输入只得到一份最终段序列和一个终态。
2. **TTS + Motion Segment**：Persona speech/Provider 结果 → `persona_result_id`、段索引、`message_id` 和 sequence 绑定 → 音频 artifact 与动作关联 → Segment 发布 → 前端播放/动作结束。区分 Provider 完成、合成完成和桌面播放完成。
3. **用户打断**：确认中断入口、当前 Turn/event、Orchestrator 终态、TTS/STT 取消通知、Turn 所属动作任务清理、待发布输出清理和迟到回调处理。不得由 Adapter 伪造 `playback_finished`。
4. **断连/重连**：确认 transport disconnect 到 Turn、SpeechIngress、session、identity map、媒体队列、Orchestrator 和重新连接的清理/初始化顺序；断连后旧连接任务不得向新连接发布。

以下三个 owner 继续分开记录，不因字段名称相似而合并：`InteractionOrchestrator` 的 Turn/Segment 状态投影、`PersonaTurnSessionRegistry` 的 Persona 结果身份、桌面运行时的实际播放 ledger。`OutputSegmentCoordinator` 仍是最终输出段聚合与发布 owner，桌面仍是播放时钟 owner。

**完成标准：** 四条链均有当前源码调用路径和至少一条 AG99 真实运行证据；任何发现的重复 owner 通过一个小变更处理并复验。若链路运行正常且无重复写入，则保留现状，不为“统一结构”而重构。

### 阶段 5：组合根 factory（条件性）

当前 `platform_adapter.py` 是 Platform 生命周期 owner 和实例组合根。文件较长不是启动条件。只有阶段 0/4 或测试工作暴露以下具体问题之一，才提交单独提案：

- 多处重复构造同一组服务，修复配置或生命周期缺陷必须复制改动；
- 不能在不启动完整 AstrBot Platform 的情况下测试纯装配行为，且该隔离直接阻碍必要验证；
- 启停、断连、reload 有组件遗漏或双重清理，且根因是构造/销毁职责无法集中表达。

提案要指出现有调用路径、重复事实、预期 factory 输入/输出、生命周期 owner、改动文件和验证方式。获准开始后一次只抽一个职责。若没有以上证据，阶段 5 标为“不需要”，不拆文件。

### 阶段 6：AstrBot 后续维护

只有 AG99live 的阶段 0—4 验收完成、宿主边界稳定后，再启动 AstrBot 结构优化。AstrBot 当前有 19 个已修改文件和新增测试、`debug.log` 未跟踪内容；先独立归整和验证这批工作，不与 AG99live 架构改动混成一个提交。持续吸收官方更新仍是维护方向，不等于直接迁移到官方版本。

## 执行模型的工作协议

把本文交给其他模型执行时，要求每轮只处理一个编号事项：

1. 先报告目标、风险、涉及文件、调用链、行为不变量和验证命令；此时不要顺手改相邻模块。
2. 核对目标文件是否有未提交改动。只编辑 AG99live 插件源码和该事项直接对应的测试；本计划或状态文档只在实际进度/证据改变时更新。
3. 先做最小实现，解释每个变更如何改变依赖方向或删除重复 owner；不以减少行数或达到百分比为目标。
4. 运行一个最小相关测试/静态检查并复核 diff。失败时先判断实现缺陷、过时断言还是测试 stub 不完整，不准删断言、放宽协议、加 fallback 来“变绿”。
5. 汇报通过项、失败项、未执行项和运行时证据缺口，然后停止，等待审阅后再取下一项。不要自动提交或继续下一阶段。

允许编辑范围：`astrbot_plugin_ag99live_adapter/` 中与当前事项直接相关的源码和测试；必要时更新本文的对应状态。AG99live 的部署目录 `data/plugins/astrbot_plugin_ag99live_adapter` 是生成运行目录，不是源码；不要直接编辑或删除，也不要覆盖用户数据，包括 `debug_exports` 和 `live2ds/*/ag99`。不得顺手改 `D:\GitHub\AstrBot` 或官方 checkout。

开始时执行 `git status --short` 并保留已有改动。对源码改动按事项选择检查，例如：

```powershell
Set-Location D:\GitHub\AG99live\astrbot_plugin_ag99live_adapter
python -m pytest tests/unit/runtime/<相关测试文件>.py -q
python -m ruff check <本次修改的Python文件>
python -m compileall -q <本次修改的Python文件>
git diff --check
```

仓库现有工具以实际环境安装情况为准；命令不可用时报告，不要擅自安装或扩展依赖。架构/跨仓库契约变更、测试结果无法解释、工作区出现相关未提交改动、运行验收不可执行或发现需要改 AG99 Core 时，停止在当前事项并提交证据与阻塞原因。

## 验收标准

### 静态和契约

- 官方及 AG99 版本/commit 和兼容矩阵明确。
- 公开 API 已使用当前维护分支实际提供的导出；剩余 `astrbot.core` 调用均标注为宿主扩展、当前分支缺少公开替代品，或待单项迁移，不以静态归零为目标。
- 中立 Provider contract 不携带完整宿主 event。
- Turn/Segment 身份、事件顺序、失败状态与唯一终态保持当前协议语义。
- 只有触及协议时才运行 `protocol/schema_manifest.json`、TypeScript/Native 对应契约检查；纯 Python 依赖收口不扩大成全仓测试。
- Platform 多实例、插件 reload、任务取消和资源关闭 owner 有明确源码路径与实际宿主证据。
- 每个阶段的测试结果区分成功、失败、未运行；旧结果重跑后再作为当前基线。

### 真实宿主验收

- 近期提交先在当前 AG99 宿主验证；官方 AstrBot 的双宿主兼容矩阵不是本轮第一门槛，除非用户明确将官方兼容列为本次交付范围。
- 当前 AG99 插件可加载，Platform Adapter 可启动、停止和重连。
- 普通文本 Turn 完成一次最小回归；用户已确认常规对话链路可用，不重复把常规行为写成未验收。
- TTS/Motion、用户打断、断连清理和旧结果迟到按阶段 0 清单核验。
- 官方基础模式和 AG99 增强模式分别记录能力差异；缺失 `interaction` hooks 不得报告为 Persona Motion 等价通过。
- Provider 失败、TTS/Motion 失败、用户打断、断连和迟到结果均正确收口。
- 配置和插件数据路径保持兼容，真实读写通过。
- 缺失增强 capability 时，降级清晰且不伪造成功。

上述宿主验证不能替代既有真实桌面、模型和音频验收；那些缺口仍记在[当前状态与验收边界](../01-架构与结构/06-当前状态与验收边界.md)。

## 暂不做

- 不合并 AG99live 与 AstrBot 源码来消除边界问题。
- 不因文件较长直接拆类或搬迁目录。
- 不先大改 AG99 Core，再猜测插件需求。
- 不新建 AG99live 内部 PluginManager、Provider Manager、Conversation Manager 或认证层。
- 不改变协议版本、输出终态或桌面播放时钟 owner。
- 不以“兼容”为由保留无明确外部需求的旧实现路径、宽泛 fallback 或静默吞错。
- 不编辑生成的 `data/plugins/astrbot_plugin_ag99live_adapter` 部署目录。

## 下一步

临时媒体、运行时配置目录、文本流能力检查和 pre-action Persona 投影的宿主依赖已收口到 AstrBot adapter/ProviderRegistry 边界；AG99live 不直接管理 AstrBot Memory，会话历史桥接只读 AstrBot 记录。相关运行行为仍待用户重载后验证。

Electron 动作实验室窗口、无消费者的 base action preview 快照及配套传输已移除；Web 动作实验室保留并通过 SSE 接收 MotionLab 记录，调轴预览继续复用 ModelEngine 的编译动作入口。桌面设置自动刷新只读取缓存快照；用户手动刷新时才逐项查询桌面端。光标凝视采样仍以可配置的 100 ms 周期调用 Electron 读取全局光标位置，限于桌宠可见、模型就绪且未收音时运行；现有设计没有等价的无 hook 全局指针事件入口，因此暂不替换为另一套后台 hook。

提交 `a5cc9ff1` 完成 Electron Action Lab 移除、MotionLab SSE 与 Web 调轴预览；提交 `a0a2a5f3` 将桌面设置自动刷新改为缓存快照读取。两次 post-commit 部署均成功，但 AstrBot 尚需重载，桌面播放链路仍需现场确认。

下一步继续按功能必要性和唯一 owner 审阅 Web 控制面板与 Electron IPC；Electron IPC sender 权限项仍按用户决定暂缓处理。另有一批用户进行中的字幕远程访问改动尚未提交：服务改为监听 `0.0.0.0` 后，字幕页、CSS 编辑接口和事件流的访问范围需单独确认认证/网络边界，再进行该批提交审阅。不要把这批改动混入上述两个提交。
