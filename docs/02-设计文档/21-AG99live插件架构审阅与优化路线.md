# AG99live 插件架构审阅与优化路线

> **状态：源码审阅与建议；尚未开始运行时代码重构。**
>
> **审阅日期：2026-12-17**
>
> AG99live 基线：`D:\GitHub\AG99live`，`main`，`99c3602f`。
> 官方对照：`C:\Users\Administrator\Downloads\AstrBot\AstrBot`，`master`，
> `7164625377d7bb2f0386048b08461b68862fea55`，项目版本 `4.30.5`。
>
> 官方 checkout 在审阅时无未提交改动。本文没有修改它。AG99live 插件源码是唯一编辑对象；生成部署目录不作为源码处理。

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

本轮检查了插件源码、AG99live 架构图和设计文档，以及用户提供的官方 AstrBot checkout。静态搜索统计出 13 个生产模块引用 `astrbot.core`；额外 5 个命中来自测试。

没有启动官方 AstrBot 或 AG99，没有真实验证插件加载、Platform 实例生命周期、Provider/TTS、桌面播放或 Live2D。没有逐符号审阅 AG99live Electron/Native 运行时。源码行数用于定位审阅热点，不直接证明冗余或应拆分。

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
| `MessageSession`、`MessageType` | 经 `astrbot.api.platform` 导出；官方自身也有宿主内部使用 | 插件当前从 `astrbot.core.platform` 导入，可改用公开导出以降低内部路径依赖 |
| `TTSProvider` | 当前从 `astrbot.core.provider.provider` 导入，未由 `astrbot.api.provider` 导出 | 仍依赖内部类型；需核对 Context 公开 TTS 获取 API 是否足以删除 `isinstance` 绑定 |
| `register_persona_effect`、interaction result contributor、Prompt extension、reply-ready consumer 和 Persona segment hooks | 官方 checkout 中没有 AG99 使用的 `astrbot.core.interaction` API/类型 | `core_compatibility.py` 将增强能力判为不可用，注册入口返回失败并关闭 AG99live Persona Motion 等增强交互 |
| `astrbot.core.memory.*` | 官方 checkout 中没有该目录 | `services/input_preparation.py` 将其按可选能力导入；预热/准备路径不可用，不等同于主要对话路径失效 |
| `get_astrbot_*_path` | 当前和官方 checkout 均提供公开 `StarTools.get_data_dir(plugin_name)`；当前的 `astrbot.api.util` 尚未导出路径 helper | 插件专属数据目录可走 StarTools 公共 API；通用 AstrBot 临时目录仍依赖内部 helper | 插件数据目录已切到 `StarTools.get_data_dir`；临时媒体目录另行评估，不把数据与临时文件混用 |
| `plugin_admission`、运行时 Observation sensor、AG99 专用 body reaction | AG99 扩展未出现在官方源码中 | 属于 AG99 专属能力；要么作为可选扩展降级，要么向官方提出通用公共接口 |

静态调用链 `main.py -> middleware.register_ag99live_interaction_contributors()` 在当前官方缺少完整 interaction contract 时会提前返回；body reaction dispatcher 在该分支不会被导入。由此不能断言“缺少 `astrbot.core.interaction` 就必然导致插件 import 失败”。正确结论是增强交互能力被禁用；实际插件能否加载仍需在官方 checkout 运行验收。

## 主要发现

### A1. AstrBot Core 依赖仍散落在宿主 adapter 之外

**风险：高。** 官方接口变动的影响范围越过命名清晰的适配目录。

13 个生产模块导入 `astrbot.core`，包括：

- 入口/兼容代码：`platform_adapter.py`、`platform_event.py`、`core_compatibility.py`、`adapters/astrbot/admission.py`、`adapters/astrbot/provider_registry.py`。
- 其他层：`middleware/body_reaction_dispatcher.py`、`middleware/interaction_motion/independent.py`、`motion/text_stream.py`、`runtime/pre_action.py`、`runtime/plugin_runtime.py`、`services/history_service.py`、`services/input_preparation.py`、`services/media_service.py`。

宿主专属 adapter 引用 Core 本身并不意外；问题在 `motion/text_stream.py`、`middleware/body_reaction_dispatcher.py`、service/runtime 等模块也直接使用宿主 API。`core_compatibility.py` 已有 feature probe，但目前不是所有调用点都经同一个 adapter 能力对象。

优先收口那些有官方公开替代品的调用，例如用 `astrbot.api.platform` 导出的 `MessageSession`/`MessageType`。对 Core 私有 API，先用官方 checkout 建立兼容矩阵，再决定移入 adapter、禁用可选能力，还是向上游补公共能力。

### A2. 当前官方版没有 AG99 的增强 interaction contract

**风险：高。** 插件源码可为官方版关闭增强能力，但不提供与 AG99 相同的 Persona/Motion 功能。

AG99 的 interaction/prompt API 不是当前官方版本的插件公共接口。插件通过 `supports_interaction_contributors()` 做整体能力判定；缺失时注册流程返回 `False`，并关闭 Persona Effect。官方插件目标应定义成两级能力：

1. 官方基础模式：Platform Adapter、普通事件/对话接入、可用的媒体与 Provider 能力。
2. AG99 增强模式：Persona Motion、Prompt extension、segment hooks、reply-ready 和 Observation 接入。

应把这两个模式作为明确产品契约和 CI 目标，而不是在 UI 或发布描述中笼统称为“兼容”。向上游提交宿主改动时，优先提出可服务多插件的一般 API，不要求官方接纳 AG99 特有产品决策。

### A3. 中立 Provider 请求仍能夹带宿主 event

**风险：高。** 中立协调器的独立性受到隐式宿主上下文影响。

`providers/contracts.py` 的 `metadata/context` 接受 `Mapping[str, Any]`。`adapters/astrbot/capabilities.py` 的 `generate_motion()` 从 request context 读取 `event`，之后调用 `independent.py` 中依赖 AstrBot event/runtime bundle 的动作路径。端口签名中立，但部分真实语义仍由宿主对象承载。

建议按能力显式传递动作所需的准备上下文、身份、取消控制及诊断关联。AstrBot adapter 负责从 event 构造该 DTO；Orchestrator/Provider contract 不携带完整 event。先做静态调用链和字段 owner 清单，不先创建新的宽泛 Context wrapper。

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

`AstrBotCapabilityBinding.cancel_tts()` 和 `cancel_motion()` 当前仅记录诊断日志；实际停止通过其他 Turn/event 路径发生。该实现未必错误，但接口名称容易让读者以为两个能力支持 request-level cancellation。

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
| `platform_adapter.py` | 内部 `MessageSesion` 类型、插件数据路径 | 平台宿主边界；当前分支尚未公开 session 类型；插件数据路径已改用 `StarTools.get_data_dir` | 等维护分支公开等价 session API 后迁移；继续盘点其他内部宿主依赖 |
| `platform_event.py` | `InteractionExpressionError` | 阅读评论回调的跨边界异常契约；AG99 Core 按此类型分类播放失败 | 暂留在宿主边界；更换类型需要同步调整 AG99 Core 调用方 |
| `adapters/astrbot/admission.py` | `astrbot.core.plugin_admission` | 可选宿主接纳/准入扩展；缺失时不提供该扩展能力 | 保持在 AstrBot adapter，明确无该能力时的行为 |
| `adapters/astrbot/provider_registry.py` | 内部 `MessageSession`；`MessageType` 使用公开 API | 宿主的 TTS 获取方法本身校验并返回 TTS 类型；Adapter 的重复 `isinstance` 已移除。官方同步 getter 已标记待迁移，当前分支尚未提供异步 getter | `MessageSession` 等上游公开导出后再迁移；吸收异步 TTS getter 后再调整调用接口 |
| `middleware/body_reaction_dispatcher.py` | `astrbot.core.interaction.reply_ready` | 依赖 AG99 专属 reply-ready 生命周期 | 将宿主回调接线集中在 adapter；增强能力缺失时明确关闭 |
| `middleware/interaction_motion/independent.py` | `interaction.turn_state`、`interaction.context_builder` | 读取宿主 Turn deadline 和 persona prompt projection | 通过显式 Motion 请求 DTO/能力端口传入所需字段 |
| `services/input_preparation.py` | `astrbot.core.memory.*` | 可选记忆准备/预热路径；不等同于普通对话输入 | 移到宿主 capability binding，并记录能力缺失时的可见行为 |
| `motion/text_stream.py` | `astrbot.core.provider.supports_text_chat_stream` | Provider 流式能力探测 | 由 AstrBot Provider adapter 提供中立 capability，不让 Motion 层探测宿主 |
| `services/history_service.py` | 内部 `MessageSession`/`MessageType` | 历史读取的宿主 session 构造；官方公开 API 已导出对应类型 | 改用公开导出并做历史读取边界验收 |
| `services/media_service.py` | 内部 `astrbot_path` 临时目录 | 宿主路径耦合 | 由 adapter 注入插件可写临时目录或正式数据目录 |
| `runtime/plugin_runtime.py` | 内部 `astrbot_path` 配置目录 | 插件配置路径及模块级 Context/config 状态 | 路径解析收敛到宿主 adapter；单例作用域另行验收 |
| `runtime/pre_action.py` | 内部 persona resolver、prompt persona segment builder | 可选预动作需要宿主 persona 解析和 Prompt 转换 | 将解析结果投影为中立输入；区分官方基础行为与 AG99 扩展行为 |

### Turn 与 Segment owner 表

| 事实/状态 | 当前权威 owner | 协作者或镜像 | 清理/终态边界 |
|---|---|---|---|
| 前端 Turn ID 与 AstrBot Turn ID 的映射 | 每个 Platform 实例的 `TurnIdentityMap` | `TurnCoordinator` 注册、绑定、解析 | Turn 终止或断连时由协调路径清理 |
| 当前输入 Turn 指针 | `SessionState.current_turn_id` | `TurnCoordinator` 更新；用于当前输入/忙闲判断 | Turn 终止后重置；它不是历史 Turn 注册表 |
| Turn 准入快照、活动 AstrBot event、计时和终态发布去重 | `InteractionOrchestrator` 的 lifecycle registry | `TurnCoordinator` 负责触发并提供宿主清理回调；生命周期和协议路由均要求 Orchestrator 已挂接 | Orchestrator 发布终态并通知清理回调；发送失败时回滚终态占位 |
| Provider Turn/Segment 生命周期观察 | `InteractionOrchestrator._turns` | Provider bridge 事件写入；`snapshot_turn()` 对外形成快照 | 这是诊断/查询投影；不能与 `terminal_results` 或线上的段发布形成第二权威 |
| 逻辑输出段聚合、顺序、最终发布、增量 writer、音频信用 | `OutputSegmentCoordinator` | 消费 Provider/Persona 输出；发布后向 Orchestrator 记录只读段快照 | Turn 终止/连接重置时关闭队列、writer 和 credit 并清理段状态 |
| Persona result、Persona segment 身份及其后台任务 | `PersonaTurnSessionRegistry`，由 `RuntimeState` 持有 | `main.py` hooks 与 `OutputSegmentCoordinator` 创建/引用结果及段身份 | Turn 取消/终止时取消任务并退休 session |
| 输入音频 stream、VAD、ASR session 和 partial transcript | `SpeechIngressService`，由每连接的 `TurnCoordinator` 持有 | `TurnCoordinator` 路由音频协议并映射 capture Turn/VAD Turn | seal/end/interrupt、捕获失败和连接关闭时由 SpeechIngress 清理 stream |
| 桌面真实播放时钟和播放 ledger | TypeScript 或 Native 桌面运行时 | Adapter 接收 `playback_finished` 等回执；段协调器管理发送队列和音频信用 | 桌面运行时产生播放终态；Adapter 不重建或接管播放时钟 |
| Platform 实例内组件装配与启动/关闭 | `OLVPetPlatformAdapter` | 创建 RuntimeState、TurnCoordinator、Provider bridge 和 Orchestrator | Platform 生命周期负责启动、断连和关闭；组件 factory 尚未抽出 |

**Owner 判断：** 当前生产路径中，Turn 终态的唯一发布闸门在 `InteractionOrchestrator`，最终输出段的唯一聚合/发布 owner 在 `OutputSegmentCoordinator`。`InteractionOrchestrator` 里的 Segment 状态是 Provider 生命周期快照；`PersonaTurnSessionRegistry` 的 Segment 是 Persona 结果内部身份；桌面播放 ledger 则是实际播放事实。这三种 Segment/播放状态用途不同，不能仅凭字段重名合并，也不能相互替代。

**已收敛：** 生产构造顺序确认 `TurnCoordinator` 在 transport 接收连接事件前挂接 `InteractionOrchestrator`。本轮移除了 `_local_*` 生命周期 stores、独立终态发布/等待/取消/计时代码和未挂接时的协议、输出段备用分支；协调器入口现在要求唯一 owner 已挂接。旧测试中专门构造无 Orchestrator runtime 并验证备用生命周期的用例已删除。真实 AstrBot + 桌面连接仍需按验收矩阵验证。

## 实施顺序

### 阶段 0：固定官方和 AG99 支持基线

记录两份宿主的版本、commit、Python 版本、插件加载入口及公开能力。将功能分成“官方基础模式”和“AG99 增强模式”，逐项记录缺失行为。用户提供的官方 checkout 可以作为当前对照点，但应在项目决定支持范围后建立可复现 CI checkout/version。

### 阶段 1：宿主依赖与事实 owner 清单

已完成 13 个生产模块的 `astrbot.core` 静态导入盘点，并为 Turn、Segment、Persona result、输入流、桌面播放和终态列出当前 owner。该盘点确认了生产主路径的权威 owner，并已移除未挂接时的局部 stores 和备用生命周期实现；TTS/Motion/STT 取消顺序、Platform 多实例和插件 reload 仍需动态宿主验收。

完成标准：已满足静态清单部分；真实验收仍需分别确认官方基础能力和 AG99 增强能力模式。

### 阶段 2：收敛公开 API 与私有 Core 依赖

优先将官方已有公开替代品的 import 转到公开 API；将其余 Core 调用集中到 `adapters/astrbot`；可选 AG99 能力以显式 capability 提供，并保证缺失时不影响基础路径。不能仅靠宽泛 `getattr`/静默 fallback 掩盖契约缺失。

完成标准：Domain 和应用协调器不直接导入 `astrbot.core`；剩余 Core 引用只存在于宿主 adapter 或经过明确审批的插件入口，并有官方/AG99 模式测试。

### 阶段 3：显式 Provider 上下文和生命周期

按能力逐步消除 `metadata/context` 中的完整宿主 event 和未约束对象。先处理 Motion event/context，再核对 TTS artifact 与 STT/Provider cancellation。DTO 只包含真实需要的字段。

### 阶段 4：收敛 Turn/Segment owner

以普通文本 Turn、带 TTS/Motion 的 Segment、打断 Turn、桌面断连恢复各追踪一条真实调用链。基于事实 owner 表逐项移出重复读写和协调，再决定是否拆分现有 Coordinator。

### 阶段 5：整理组合根并双宿主验收

保留 Platform Adapter 的实例生命周期；将实例装配整理为独立 factory/assembly。分别在官方 AstrBot 和 AG99 验证插件加载、Adapter 生命周期、文本对话、历史、TTS、Motion、STT、打断/断连、配置和控制页。只有出现明确宿主缺口时才调整 AG99 Core 或向官方提出通用 API。

## 验收标准

### 静态和契约

- 官方及 AG99 版本/commit 和兼容矩阵明确。
- 应用协调层/Domain 不直接导入 `astrbot.core`；剩余私有调用归属清楚。
- 中立 Provider contract 不携带完整宿主 event。
- Turn/Segment 身份、事件顺序、失败状态与唯一终态保持当前协议语义。
- `protocol/schema_manifest.json` 与 TypeScript/Native 生成契约检查通过。
- Platform 多实例、插件 reload、任务取消和资源关闭 owner 已确认。

### 真实宿主验收

- 插件在官方 AstrBot 和 AG99 分别成功加载，Platform Adapter 可启动、停止和重连。
- 官方基础模式完成文本 Turn、会话历史及可用的 TTS/媒体路径。
- AG99 增强模式验证 Persona Motion、Prompt/segment hooks、reply-ready 和 Observation 能力。
- Provider 失败、TTS/Motion 失败、用户打断、断连和迟到结果均正确收口。
- 控制页的配置读写和持久化在支持的宿主中符合约定。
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

插件数据目录已从 `astrbot.core.utils.astrbot_path.get_astrbot_plugin_data_path()` 切换到公开 `StarTools.get_data_dir(plugin_name)`；当前 checkout 与官方 checkout 均有该 API，且数据目录命名保持不变。`MessageType` 已改为公开导入；`MessageSession` 在当前分支尚未公开，仍需使用内部导入。TTS getter 的重复类型检查已移除；当前分支尚无官方 checkout 提供的异步 TTS getter。`InteractionExpressionError` 暂保留为宿主扩展契约，因为 AG99 Core 依赖该类型识别阅读评论播放失败。所有改动以当前 AstrBot 分支为主验收环境；官方 checkout 用于持续吸收更新时的兼容性对照。
