# ARDY 身体动作生成双链路接入计划

**状态：阶段 1A 的五项源码修复已完成并复审，下一步由用户进行阶段 0/1A 实机联调。** 现有运行记录仍只有 CLI 连续生成。普通对话保持原动作路径，尚未启用 ARDY。见[修复记录](#review)、[部署准备](#deploy)和[实机验收清单](#next)。

| 范围 | 当前证据 | 尚不能认定 |
| --- | --- | --- |
| Windows ARDY | 同一 CLI 生成过 3 个窗口；独立 WebSocket 服务已有源码 | 模型随服务成功加载、并发安全及断线恢复 |
| Linux Adapter 与 Web | 已改为按 URL 请求；仓库控制页入口引用的 JS 包含 `service_url` 和 `control/motion-lab/ardy-preview` | Linux 已更新、设置已持久化、已接收真实远端 chunk |
| Electron / Mk6 | `LAppAdapter` 已转发轨迹启动和释放；窗口和实现共用必需接口 | 桌面成功接收、可见动作、恢复与释放 |
| 对话模式 | 已列出分段身份和音频时钟设计 | 尚未实现链路选择器、表情分工或分段身体轨迹 |

## 1. 目标与决策

AG99live 当前的动作表现已经达到可用基线。本计划不重写或下线当前链路，而是增加一条可独立验证、可选择启用的新链路：

1. 先验证 ARDY 是否能在目标 Windows 环境中稳定生成连续动作。
2. 验证通过后，增加“ARDY 身体动作 + 大模型面部表情”的新模式，与现有模式并存。
3. 新模式经过实际使用验收后，再研究由文本模型直接生成对话和表情参数、ARDY 并行生成身体动作。

旧链路始终保留。当前 ARDY 开关只授权手动预览。阶段 1B 才提供显式切换；新模式故障时不自动伪装成旧链路成功。

### 1.1 本计划的非目标

- 不删除、改写或改变现有动作链路的内部协议和行为。
- 不让 ARDY 原始骨骼数据进入 `engine.motion_intent.v4` 或 `engine.parameter_plan.v3`。
- 第一阶段不实现 3D 渲染或 3D 骨架重定向。
- 不把面部表情、口型或语音合成职责交给 ARDY。
- 不在未经模型实机校准的情况下启用 Mk6 目前 Profile 标记为 `debug` 的轴。
- 不以 C++ Native Runtime 的旧协议作为 TS/Adapter 新链路的接口依据。

## 2. 当前基线

### 2.1 现有稳定链路

现有生产链路保持原样：

```text
Persona / 动作 Provider
  -> engine.motion_intent.v4
  -> Python MotionPlanService
  -> engine.parameter_plan.v3
  -> output.segment.v7
  -> Electron ModelEngine / ActiveParameterMixer
  -> Cubism Live2D
```

现有链路继续负责对话段中的动作生成、表情和播放关联。新链路不替换它的编译器、协议或生命周期。

### 2.2 ARDY 接口与运行边界

ARDY 模型和 CLI 在运行 ARDY 的 Windows 主机上。Windows 服务负责持有常驻 `ardy-cli.exe`，并通过 WebSocket 向 Linux Adapter 提供一次生成请求：

- Adapter 发送带 `request_id` 的英文动作提示词；服务回传 `motion.chunk` 和 `motion.completed`，两条消息都绑定该请求。
- 服务把 CLI 的 JSONL 输出封装为 WebSocket 消息；CLI 本身没有逐请求 ID，服务端因此只允许一个活跃生成。
- CLI 当前输出 `ardy.motion_chunk.v1`，目标是 Core27、20 FPS、每个窗口 40 帧，即 2 秒。
- 输出包括骨骼位置、局部旋转、根节点位置和脚部接触信息。
- ARDY 输出的是 3D 骨骼数据，不是 Live2D 参数。
- Adapter 在网络边界再次校验协议版本、请求 ID、服务 session、帧起点和 chunk 结构，再执行 Profile 重定向。

2026-12-27 已在当前 Windows 环境用一个常驻进程连续发送 3 个英文提示词，收到 3 个连续的 40 帧 chunk，`start_frame` 为 `0/40/80`，末尾有 `stream_end`；schema、帧数、关节数、数组长度和数值有限性均通过检查。这证明了本次进程内的连续 JSONL 传输可用，但还没有证明长时间运行、异常恢复、Profile 重定向或 Live2D 视觉效果。

<a id="review"></a>

### 2.3 审阅后修复记录

| 编号 | 原问题 | 当前源码处理 |
| --- | --- | --- |
| A · P0 | 窗口接口可选，`LAppAdapter` 缺转发，正常轨迹也会被拒绝 | `BodyMotionPlayer` 约束窗口、运行端口和适配器；`main.ts` 注册真实实例时走类型检查。`lappadapter.ts` 通过当前 `LAppModel` 启动和释放轨迹 |
| B · P1 | 两个连接能拿到同一个起始帧，握手后还可能换进程 | Windows 服务在 `prepare()` 前独占 CLI，直到响应或异常清理结束。忙时直接返回 `service.error / ardy_service_busy`。握手后进程失效则本次失败，下次请求再启动。两端拒绝 `quit`、`exit` |
| C · P1 | 已预热的新会话从非零帧开始时，客户端会一直拒收 | `service_client.py` 用地址和 session 标识进度；允许从合法的整窗起点接入，同会话禁止倒退。chunk 和 completed 的请求、session、起点和帧数必须与本次握手一致才推进本地进度 |
| D · P1 | 断连只结束桌面回执，推理仍占用预览入口，短对话结束后可能收到旧结果 | `preview.py` 将生成、绑定发送和回执放在一个可取消任务中。断连、停止、输入打断及相关配置或 Profile 失效时释放占用并取消任务。交付前再查选中模型、配置、输入状态和轮次计数。迟到回执与清理只匹配原请求 |
| E · P2 | 回车绕过禁用条件；六轴被误作六条参数通道 | 点击和回车共用条件，Web 带上模型、Profile ID、revision 和 source hash，Adapter 与桌面分别核对。按 `primary/hint` 允许的非零绑定限制通道数，并校验参数唯一性、权重、值域和模型可写性 |

本机部署副本的 `Mk6_1.0`（revision 1）头部与躯干各三轴，均为 `primary` 且各一个绑定。这只是静态样本，实际参数以 Linux 当前选中 Profile 为准。手臂与 3D 重定向不在本阶段。

**仍需区分两种连续性：** CLI 承接上一窗口的姿态历史，`normalizer.py` 每窗用首帧作为相对参考。帧号连续不代表拼接后不会回中。1A 只验证单窗，1B 多窗前另定姿态基准和历史重置时机。

## 3. 目标架构

新链路与旧链路在动作生成和编译层分开，只在 Live2D 最终参数呈现处复用必要的模型运行时和参数混合能力。

```text
                         ┌─ legacy ───────────────────────────────┐
对话/Persona ──链路选择──┤ 现有动作生成 -> MotionPlanService      ├─> 现有播放链
                         │ -> parameter_plan.v3                  │
                         └────────────────────────────────────────┘

                         ┌─ ardy_body ────────────────────────────┐
对话/Persona ──链路选择──┤ 独立表达请求 -> 面部表情意图           │
                         │                └-> 大模型              │
                         │ 身体动作提示词 -> Windows ARDY 服务       │
                         │ Core27 chunk -> 数据归一化              │
                         │ -> 当前 Live2D Profile 重定向            │
                         │ -> 独立 body-motion track               ├─> 参数混合/渲染
                         └────────────────────────────────────────┘
```

最终参数混合器可以接收新链路的身体动作贡献，但新链路不得调用旧链路的 `MotionPlanService` 来伪装成语义动作，也不得要求旧链路改变输出协议。混合器只负责模型参数层的最终合成和提交，不成为新链路的动作生成或重定向所有者。

### 3.1 链路选择

首个可用于对话的版本至少有两个明确模式：

| 模式 | 身体动作 | 面部表情 | 默认 |
| --- | --- | --- | --- |
| `legacy` | 现有链路 | 现有链路 | 是 |
| `ardy_body` | ARDY + Profile 重定向 | 新链路的大模型表达请求 | 否 |

选择器必须在调用动作生成路径前确定唯一 owner。`legacy` 对话不发起 ARDY 请求。Windows 服务独立管理模型驻留，关闭预览或切回旧链路不会释放已加载的模型。`ardy_body` 模式不同时播放旧链路的身体动作。切换模式时，应先终止旧模式的活动身体动作，再启动新模式，避免两条链路同时争夺同一组身体参数。

## 4. 分阶段实施

### 阶段 0：ARDY 生成稳定性验证

**目标：** 证明 Windows ARDY 服务能通过 Adapter 使用的请求方式持续给出有效 Core27 动作窗口。

**已完成的初步证据：**

- 早期 CLI 验证中，一个常驻进程内连续完成 3 次提示词请求。
- 每次收到一个完整 40 帧、20 FPS、27 关节 chunk。
- 连续帧起点正确递增，数组尺寸符合协议，没有 NaN 或 Infinity。

**还需验证：**

- 冷启动、模型加载失败和 CUDA Provider 不可用时的明确错误。
- 通过 WebSocket 服务连续多次请求、CLI 意外退出、超时和服务重启后的行为。
- 真实生成结果是否具有可辨认的动作差异，而不只是协议格式正确。
- Windows 上实际配置的可执行文件、模型目录和 CUDA 依赖。

**通过条件：** 用户确认至少数类动作在目标机器上可重复生成且内容可辨认；连续运行和进程恢复行为可诊断。未通过前不接入正常对话输出。

### 阶段 1A：独立 Live2D 动作验证路径

**目标：** 先把 ARDY 数据映射到当前 Mk6，并从现有对话链路之外单独验证可见动作。

测试入口放在 Web 控制页的动作测试区域：用户填写 ARDY 能理解的简短英文提示词并主动触发一次生成。页面只负责配置、触发和显示状态；Electron 不新增动作实验 UI，也不做骨骼解析或重定向。

当前 `WebSocketTransport` 是单客户端。已确认 Web 控制页通过 Adapter HTTP 接口触发，Adapter 再把动作结果发送给当前 Electron 渲染客户端；控制页本身不接入桌面 WebSocket，也不改变单客户端连接所有权。

**当前调用路径（源码审阅）：**

```text
Web 动作实验室 → POST control/motion-lab/ardy-preview
  → Linux Adapter：绑定桌面连接，读取设置与当前 Profile
  → Windows 服务：service.ready → motion.generate → motion.chunk → motion.completed
  → Adapter：校验 Core27 → 头/躯干特征 → Profile 允许的参数轨迹
  → 当前桌面：system.body_motion_preview → parseBodyMotionPreview → runtimePort
  → LAppAdapter → LAppModel → ActiveParameterRuntime → Mixer
  ← system.body_motion_preview_result → Adapter → Web
```

这里有两条独立的 WebSocket 连接。`ag99.ardy_motion_service.v1` 的 `motion.completed` 只表示本次生成完成；桌面 `ok` 只表示接受播放。两个回执都不能证明最后一帧已经呈现。`bind_current_client_sender()` 防止跨连接发送，生成任务的取消由 Adapter 单独负责。

#### 1A.1 服务连接与数据规范化

- Windows ARDY 服务负责 CLI 启停、stdin/stdout、stderr 采集、模型驻留、超时和异常恢复；Linux Adapter 不再保存 Windows 可执行文件或模型目录，也不启动 ARDY 子进程。
- Adapter 通过独立 WebSocket 客户端请求生成；每次请求使用独立连接并带 `request_id`，客户端本身串行处理。
- 服务对没有请求身份的 CLI JSONL 输出执行单飞，并在 WebSocket 层补充 request/session/frame 身份。
- Adapter 在网络边界一次校验 schema、帧号、帧数、FPS、关节布局、数组尺寸、有限数值与接触标记。归一化器消费 `ValidatedArdyChunk`，不再重复扫描整个窗口。
- `engine.body_motion_track.v1` 包含模型、Profile 与 revision、来源帧号、FPS、帧数和参数轨迹。播放身份来自桌面信封的 `message_id`，不在轨迹内。原始 Core27 数组不发给渲染器。

#### 1A.2 中性骨骼动作表示

在 ARDY chunk 和渲染目标之间增加一个内部规范化表示。当前实现使用 `ag99.body_motion_features.v1`，表达头部与躯干的六个旋转特征、采样帧率和帧数；它不包含 Cubism 参数 ID，也不绑定某个 Live2D 模型。

这样分层后：

```text
ARDY Core27
  -> 通用身体动作特征/帧
  -> Mk6 Live2D Profile Retargeter
  -> 可播放的 Live2D 参数轨迹
```

六轴是 Live2D 使用的有损投影，不能还原手臂、腿和根位移。将来 3D 应从已校验的 Core27 数据处分支，复用连接、接收和校验，再进入独立的 3D 重定向器。本阶段不写 3D 播放器，也不向 Electron 传整套骨骼。

#### 1A.3 Profile 驱动的 Live2D 重定向

- 每次生成或准备播放时读取当前选中模型的 Semantic Axis Profile；不缓存跨模型的固定绑定。
- Profile 是目标模型能力边界。只有存在合法 parameter binding 且角色为 `primary` 或 `hint` 的轴可被新链路驱动。
- 参数 ID、输入/输出范围、neutral、方向和权重均从当前 Profile 解析；不得按 Mk6 参数名称硬编码 Cubism 参数 ID。
- 当前模型若没有手臂或其他身体轴，重定向器必须跳过相应特征，不能因 CDI 中存在参数就绕过 Profile 的 `debug` 标记。
- Profile `profile_id` 或 `revision` 不匹配时拒绝播放；模型切换时清空旧 track。
- 当前代码用 `±45°` 作为首轮预览归一化参考，超过范围的角度会截断到 Profile 轴值域边界。它只是让第一轮实机预览可运行的临时比例，不代表 Mk6 已校准，也不能作为后续对话模式的最终幅度依据。
- 动作方向与最终幅度必须通过 Mk6 实机预览确认；不能仅凭骨骼名称或“看起来合理”的常量推断。阶段 1A 验收记录中应注明实际观察到的方向、幅度和需要调整的轴。

#### 1A.4 独立播放与低层融合

- 新身体动作使用独立 track/state owner 和独立协议，不经过现有参数计划播放器。
- 播放按 ARDY chunk 的 `fps` 和帧索引推进，不增加旧的 `duration_hint_ms` 类时长字段。
- 新 track 的每个值最终必须通过当前模型参数范围约束和既有低层参数混合路径提交。
- 身体动作 track 必须声明其拥有的 axis/parameter 集合；不能覆盖面部表情和口型参数。
- 新旧模式切换、模型切换、用户打断和 ARDY 服务失败都要使该 track 进入明确终态并释放身体参数。

**阶段 1A 验收：**

- 用户可以单独发起 ARDY 动作验证，不需修改或启用旧链路。
- 当前 Mk6 的动作由实际选中的 Profile 决定，Profile 未开放的参数不被驱动。
- 单次预览按 20 FPS 播放 40 帧，约 2 秒后进入 160 ms 释放，不能倒放或停在末帧。服务帧号递增与视觉跨窗连续分别验收；1A 只播放单窗。
- ARDY 服务失败不会使 Live2D 主渲染停止。
- 用户能看出至少两种 ARDY 提示词在 Mk6 上产生不同且合理的身体表现。

以上是实机验收条件。源码已接通启动、混合和释放路径；视觉效果与终态需看真实 Mk6。

### 阶段 1B：可选择的对话混合链路

只有阶段 0 和 1A 通过后才进入此阶段。

**目标：** 让用户在旧链路和新链路间切换；新模式下大模型负责面部表达，ARDY 负责身体动作。

新模式的对话文本和 TTS 保持当前已验证的对话路径。身体动作和表情使用独立编排：

1. 新模式的动作/表达请求提供一份清晰的面部表情意图，以及 ARDY 可执行的简短英文身体动作提示词。
2. 面部表达由大模型请求产生，输出字段只涉及当前 Profile 支持的面部表达能力。
3. 身体动作提示词交给 Windows ARDY 服务，得到 Core27 chunk 后再按当前 Profile 重定向。
4. 两者通过同一对话/Persona 分段身份和播放时钟关联，但各自拥有独立数据契约。

实施前必须先审阅现有 Persona、独立动作 Provider、表情意图和输出分段的真实调用路径，确定“表达请求”应该复用哪些 provider/context 能力。可以复用底层 Provider 请求 API 和通用上下文构造函数；不能为了接入而改写旧链路 Prompt、输出 schema 或动作编译逻辑。

新模式中的身体轴和面部轴必须分区，避免两个生成器向同一参数写值。若 Profile 中无法证明某轴属于哪一侧，则先排除该轴，等待实际模型校准。

#### 1B.1 已核实的源码接入边界（2026-12-27）

- Persona 分段入口是 `handle_persona_expression_segment_ready`。它提供 `turn_id`、`persona_result_id`、`segment_index`、`message_id`，以及该段的 `speech`、`actions` 和 `tendency`。新链路应在此边界旁独立编排，不能改变现有独立动作生成路径。
- 当前 `output.segment.v7` 的 `motion` 槽严格表示 `engine.motion_intent` 或 `engine.parameter_plan`。`output.segment_motion` 也只接受同一版本的旧动作槽；ARDY 参数轨迹不能放入这两个位置，也不能调用 `MotionPlanService` 转成旧动作。
- `TurnPlaybackSessionStore` 以 `(turn_id, message_id)` 原子提交对话段；`PlaybackTimelineRuntime` 为同一段建立音频播放时钟，并提供可读取的当前播放进度。阶段 1A 预览在桌面收到轨迹时启动本机单调时钟，只适用于独立预览，不能作为 1B 的同步时钟。
- 1B 应增加独立的分段身体轨迹交付类型，并注册为该段播放时间轴上的独立表现 Sink。首个建议类型名为 `output.segment_body_motion`；它携带 `engine.body_motion_track.v1`、`persona_result_id`、`segment_index` 和段内 `offset_ms`。该类型只承载 ARDY 身体轨迹，不改变 `output.segment.v7`、`output.segment_motion` 或旧链路动作槽。
- 身体轨迹以分段音频时间为坐标。若结果在音频开始前到达，等待同一段的音频时钟启动；若结果在播放中到达，根据当前 `currentTimeMs - offset_ms` 直接选取对应帧，不从消息到达时刻重新播放轨迹。音频已结束、Turn 已终止或当前进度超过轨迹窗口时，拒绝迟到结果，不补播到下一段。
- 首版 ARDY 窗口为 40 帧、20 FPS，即 2 秒。它只覆盖 `offset_ms` 起始的窗口，不代表完整语音时长。需要覆盖更长分段时，必须由后续独立窗口及明确的段内偏移扩展，不能循环首窗或猜测语音时长。
- 身体 Sink 的终态与音频/旧动作 Sink 分开记录，但共享同一段时钟；打断、Turn 终止、桌面断连和 Profile 更新都必须结束该 Sink。ARDY 失败只结束身体表现，不得阻断文本、TTS、口型或面部表达。

**模式失败规则：**

- `legacy` 模式完全不启动 ARDY。
- `ardy_body` 模式发生 ARDY 失败时，记录带 request/segment 身份的明确失败状态；文本、TTS 和面部表达按各自契约继续。
- 不在后台静默切回旧身体动作。用户可显式切回 `legacy`。
- 默认模式保持 `legacy`，直到用户完成实机验收并主动选择 `ardy_body`。

**阶段 1B 验收：**

- 两种模式可以明确切换，旧模式行为与当前基线一致。
- 新模式下身体动作来自 ARDY，表情来自大模型；口型继续由语音链路驱动。
- 身体动作与同一回复段关联，没有跨 Turn、跨 Persona segment 或迟到结果串用。
- 用户打断、断连、Profile 更新、ARDY 服务重启后都不会留下旧动作。
- 新链路生成失败不阻断文本、音频和面部表情。
- 用户在真实 Mk6、真实 TTS 下验收动作幅度、表达效果和时序。

### 阶段 2：文本生成与面部表达合并

阶段 1B 经过实际使用后再评估，不与阶段 1A/1B 同批实现。

**目标：** 减少重复的大模型调用，并让文本和面部表达由同一个文本生成过程直接协调；ARDY 继续只生成身体动作。

预期结构：

```text
文本模型一次生成
  -> 对话文本 + 结构化面部表情意图 + ARDY 身体动作提示词
  -> TTS / 口型链路继续负责语音表现
  -> ARDY 生成身体动作
  -> 两条表现流按同一 Persona segment 和播放时钟汇合
```

阶段 2 需要单独评估流式文本、Persona 分段、表达字段稳定性、Provider 差异和 TTS 早到/晚到。它不是阶段 1 的前置条件，也不能为了追求“一次请求”破坏已验证的对话行为。旧链路仍保留为可选择模式。

## 5. 组件所有权建议

| 组件 | 所有者 | 职责 |
| --- | --- | --- |
| 链路选择器 | Adapter 组合根/配置 | 在 `legacy` 与 `ardy_body` 之间选择唯一生成路径 |
| ARDY Windows 服务 | Windows 独立进程 | 持有模型与常驻 CLI，管理单飞请求、JSONL 边界和进程终态 |
| ARDY service client | Python Adapter | 管理 WebSocket 请求身份、超时、协议校验和 chunk 边界 |
| ARDY chunk validator | Python Adapter 新模块 | 检查原始 Core27 chunk 的结构和值域 |
| 身体动作规范化器 | Python Adapter 新模块 | 将 Core27 变成模型无关的带时间动作特征 |
| Mk6 Live2D retargeter | Python Adapter 新模块 | 读取选中 Profile 并产出被许可的 Live2D 轴轨迹 |
| 新身体动作 track player | TypeScript ModelEngine/Live2D runtime | 依据消息时钟推进新链路轨迹，并提交独立参数贡献 |
| 表情生成 | 新模式的大模型表达请求 | 输出面部表达意图，不生成身体骨骼 |
| 口型和语音播放 | 现有语音/桌面链路 | 继续负责 TTS、音频播放和口型同步 |

Python 负责从 ARDY 骨架到当前模型参数轨迹的转换。TypeScript 只负责新 track 的协议校验、播放时钟、参数贡献接入和 Cubism 渲染，不重复实施骨骼重定向。

<a id="deploy"></a>

## 6. 实机联调准备

本轮同时更新 Windows 服务、Linux Adapter（含控制页）和 Electron。`motion.completed` 增加 session 和帧起点，Web 请求增加 `target`，轨迹增加 `profile_source_hash`；开发版没有旧载荷兼容路径。

1. **Windows 服务**：按 `ardy-cpp/service/README.md` 从 ARDY 仓库根启动。示例使用 `build/Release/ardy-cli.exe`、`models/fp16`、`--device cuda` 和 `--port 8765`。当前本机可查到这些模型文件和 ORT CUDA Provider DLL；仍需确认启动进程可加载 CUDA、cuDNN 并产出首窗。旧 `ardy-cpp/docs/ag99live_integration.md` 所述 Adapter 本机启动进程不是本计划的部署方式。
2. **Linux Adapter**：同步完整插件源码与 `views/control-panel` 后重载插件，浏览器重新加载控制台。确认 `motion/ardy/preview.py`、`service_client.py` 和 HTML 引用的 JS、CSS 一起交付。仅更新 Web 页面不会更新 Windows Electron 的渲染逻辑。
3. **Web 控制台 → 系统设置 → 动作生成 → ARDY 身体动作验证**：启用预览，填写 `ws://<Windows 局域网 IP>:8765`，保存后重新打开核对。地址由 Linux 发起连接，不能把 Linux 的 `localhost` 当作 Windows。Adapter 请求超时为 10–300 秒，默认 120 秒；Windows 服务有独立推理超时。生成结束后，桌面发送和回执另有 3 秒预算。
4. **Windows Electron**：运行包含 WebSDK 转发修复的版本，连接同一平台，选中 Mk6 并等待模型就绪。确认 Linux 与桌面时钟同步：当前过期判断用 Linux 的发送时间加 3 秒对比桌面 `Date.now()`，时钟偏差可能造成误拒；实际播放使用本机单调时钟。
5. **Web 控制台 → 动作实验室 → ARDY 身体动作预览**：选择与桌面一致的模型，按第 8 节逐次预览。不要用挥手验证只映射头身六轴的 Mk6。

## 7. 时序、性能与资源边界

- ARDY Windows 服务只在启动后处理 Web 动作实验室预览；`legacy` 不会自动触发 ARDY 推理。
- 服务持有一个常驻 CLI 进程，避免每次请求重复加载模型；模型和 GPU 资源由 Windows 服务所在主机占用。
- ARDY 当前按 20 FPS 输出 40 帧/2 秒窗口。新轨迹时间由帧率和帧号推导，不把固定窗口长度误当成全部语音时长。
- 进入对话后，身体动作生成应尽可能与文本/TTS 准备并行。生成完成前不能随意把动作绑定到错误 segment。
- 队列必须有界；同一 ARDY session 仍按单飞顺序处理。用户打断时，要明确丢弃尚未交付的 chunk 或等待当前生成结束后停止，不允许迟到动作重新开启已结束的播放。
- 不做无证据的 GPU 缓存或预热复杂化。先记录模型冷启动和稳态生成耗时，再根据实际体验决定预生成/缓存策略。

<a id="next"></a>

## 8. 下一步：实机联调

### 8.1 一次请求如何定位

- Windows 日志 `ARDY generating` 和 `ARDY sent`：同一 `request_id`、session、起始帧。监听成功、`service.ready` 只证明服务可访问和已创建进程，第一条真实动作返回才说明模型完成过推理。
- Linux 日志 `ARDY preview generated`：核对同一 ID 的模型、revision、起始帧、通道数、耗时。没有该行时先看 `ARDY preview result` 的拒绝原因；设置或目标在准入前无效则看 Web 提示。
- `ARDY preview result ... desktop_accepted`：Electron 已接受轨迹。若模型没动，检查当前 Profile 绑定和画面，不重复调整生成服务。`body_motion_track_profile_mismatch` 应先刷新平台和 Profile；`body_motion_preview_expired` 要核对两台机器时间。

### 8.2 实机验收记录（用户执行，全部待验证）

| 顺序 | 操作 | 通过条件 |
| --- | --- | --- |
| 1. 冷启动 | Windows 服务重启后，从 Linux Adapter 所在平台发出第一条预览 | 区分监听、进程创建、模型首窗完成、桌面接收和可见动作；记录首窗耗时 |
| 2. 连续三次 | 依次发送 `A person nods gently.`、`A person turns their upper body to the left.`、`A person tilts their head to the right.`，每次等上一条释放 | 同一新 session、无其他请求时起点为 0/40/80，每窗 40 帧；至少两种动作可分辨。记录方向、幅度、是否卡住和稳态耗时 |
| 3. 竞争与恢复 | 两个独立连接交错握手；生成中关闭连接；重启服务后先由另一连接生成一个窗口 | 忙连接不推进帧；下一次请求能恢复；已运行的 session 可从 40 接入，无需重载插件。单页面重复点击只能验证前端防重 |
| 4. 预览失效 | 生成中断开并重连桌面、禁用或换地址；播放中输入文本或换 Profile | 旧结果不补播、不串模型；重连后无需等原超时即可再次请求，普通手动预览不被长期占用 |
| 5. 基线保护 | 关闭 Windows 服务，分别操作预览和一次正常对话 | 预览明确报错；正常回复、声音、口型与原动作继续工作，普通对话不请求 ARDY |

每次记录：两端版本、模型与 Profile revision、请求 ID、session/起点、生成耗时、桌面回执、可见效果与释放结果。没有观察到的项留空。若握手成功但动作不可见，按“收到有效 chunk → 有效绑定 → 桌面接受 → 混合器实际贡献”定位，不以 Web 成功提示替代画面。

### 8.3 进入对话的条件

阶段 0、1A 的真实结果记录完成，且用户认可 Mk6 视觉效果后，才实施 1B 的模式选择、独立面部请求和按音频时钟播放的身体轨迹。先明确跨段历史归属、首帧参考与打断重置，再决定是否扩展多窗。阶段 2 等 1B 的真实 TTS 同步验收后另行评估。

## 9. 风险与回退

| 风险 | 影响 | 处理 |
| --- | --- | --- |
| ARDY 身体动作生成结果不稳定 | 新模式动作质量不达标 | 旧链路继续作为默认和可切回路径；阶段 0 不通过则停止接入 |
| Core27 到 Live2D 的坐标/角度语义不清 | 动作反向、夸张或无效 | 先建立可解释特征和 Mk6 校准；不通过预览不进入对话模式 |
| 新旧动作同时控制同一参数 | 身体抖动或两套表现互相覆盖 | 组合根只准入一条身体动作链；新旧轴集合必须做所有权检查 |
| ARDY 生成延迟或服务退出 | 动作缺失或迟到 | 独立终态；校验 segment/Profile 身份；不让动作错误地补播到后续回复 |
| Profile 切换期间存在旧轨迹 | 错误模型参数被写入 | profile id/revision 校验并清除旧 track |
| 新协议影响当前协议 | 旧链路回归 | 新增独立 schema 和 handler；旧 schema、`MotionPlanService` 及默认路径不改 |
| 阶段 2 流式对话结构复杂 | 回复延迟或段身份错误 | 阶段 2 单独审查和验收；不提前改写阶段 1 与旧链路 |

**当前 1A**：关闭 `ardy_motion.enabled` 并保存，取消在途预览；已经被桌面接收的短轨迹按原时钟收尾。需要释放显存时，在 Windows 停止独立服务。普通对话没有切换过链路。**未来 1B**：选择器切回 `legacy`，结束新模式在途生成和轨迹。

## 10. 实施前必须确认的源码事实

进入阶段 1B 前必须从当前源码逐项确定：

1. Persona 普通路径和 OLV 流式路径里，表达请求和动作请求的准确调用位置。
2. 新模式如何取得合法的 Persona segment、`turn_id`、`message_id` 和播放起点。
3. 现有表达输出是否可单独请求或解析；如果不是，阶段 1B 采用哪一个专用表达 schema。
4. WebSocket 单连接归属下，控制页面请求如何把动作结果交给 Live2D 渲染端。**已确认：** 页面调用 Adapter HTTP API；Adapter 通过 `bind_current_client_sender()` 把结果发送给当时的桌面连接，并在发送前确认连接仍是当前连接。
5. 当前 selected Semantic Axis Profile 如何同步到桌面，以及 Profile 更新时的 revision 行为。
6. 混合器已定义 `body_motion`（90）、`directPlan`（100）、`speechPosture`（110）和 `lipSync`（200）。1B 仍须明确身体与现有说话姿态等同参数贡献的分工；优先级数字不能保证唯一写入。
7. 核对 Linux 选中 Mk6 的 `primary`/`hint`、有效绑定、方向和实测幅度，不能直接沿用 Windows 副本的 revision 或参数表。

如果任一身份或渲染端路由无法从源码证明，先修订新链路契约，不通过宽泛 fallback 或时间猜测补齐。

## 11. 本次审阅证据

- **已核对**：服务与客户端的协议、chunk schema、40 帧、20 FPS、512 字符限制一致。用 uv / Python 3.12 对照本机 `models/fp16`、`models/int8` 的 `model.json`，关节名称、次序及父子关系均与当前 Core27 定义一致。未由此推断角度符号、坐标系或视觉效果。
- **静态检查通过**：Python 3.12 源码编译、Ruff、插件结构和协议清单检查、renderer 与 WebSDK 类型检查。已重建控制页，并沿 HTML 引用核对新预览请求、服务设置和错误提示。此前的 `pre_action` 测试不计作 ARDY 验证。
- **本轮未执行**：服务启动、真实模型推理、Linux 跨机调用、Electron 播放及异常场景。由用户按第 8 节验收后再决定是否推进 1B。
