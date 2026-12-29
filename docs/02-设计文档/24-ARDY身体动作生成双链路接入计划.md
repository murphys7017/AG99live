# ARDY 身体动作生成双链路接入计划

> 当前实现迁移以[27 号复用语义动作编译链路计划](27-ARDY复用语义动作编译链路迁移计划.md)为准。本文早期章节中的独立身体轨迹协议是迁移前设计记录，不代表当前正式对话目标。

**2026-12-27：阶段 1B 已完成 AG99live 源码集成，等待用户实机验收。** `legacy` 仍是默认模式；新模式只对普通带音频 Persona 段开放。Adapter、协议和 Electron 播放接线已进入当前工作区，控制页构建产物随本次提交刷新。Windows 服务源码支持请求级 `history=isolated`，并使用 FIFO 长连接队列；目标环境上的服务版本、动作方向、视觉表现与播放同步仍须实测。

[开始预览](../部署与运行.md#ardy) · [修复记录](#review) · [验收记录](#next) · [按结果分流](#decision) · [中文对话 Prompt 草案](25-ARDY中文对话动作规划与Prompt草案.md#prompt) · [1B 实施顺序](#implementation)

| 范围 | 当前证据 | 尚不能认定 |
| --- | --- | --- |
| Windows ARDY | 同一 CLI 生成过 3 个窗口；独立 WebSocket 服务已有源码 | 模型随服务成功加载、并发安全及断线恢复 |
| Linux Adapter 与 Web | 已改为按 URL 请求；仓库控制页入口引用的 JS 包含 `service_url` 和 `control/motion-lab/ardy-preview` | Linux 已更新、设置已持久化、已接收真实远端 chunk |
| Electron / Mk6 | `LAppAdapter` 已转发轨迹启动和释放；用户报告可见扭头动作 | 方向与幅度标定、重复性、恢复与释放 |
| 对话模式 | 已集成 `legacy` / `ardy_body` 选择和 ARDY 表达生成；当前迁移改为将 ARDY 身体与面部整理成统一语义动作意图，再走标准 MotionPlanService | 旧版独立身体轨迹播放器正在退出正式对话链路；真实 TTS、Mk6、Windows 服务与 Linux Adapter 联合验收仍待完成 |

## 1. 目标与决策

AG99live 当前的动作表现已经达到可用基线。本计划不重写或下线当前链路，而是增加一条可独立验证、可选择启用的新链路：

1. 先验证 ARDY 是否能在目标 Windows 环境中稳定生成连续动作。
2. 验证通过后，增加“ARDY 身体动作 + 大模型面部表情”的新模式，与现有模式并存。
3. 新模式经过实际使用验收后，再研究由文本模型直接生成对话和表情参数、ARDY 并行生成身体动作。

旧链路始终保留并作为默认模式。`ardy_motion.enabled` 控制动作实验室预览；`ardy_motion.dialogue_mode` 单独选择对话动作来源。新模式故障时不自动伪装成旧链路成功。

### 1.1 本计划的非目标

- 不删除、改写或改变现有动作链路的内部协议和行为。
- 不让 ARDY 原始骨骼数据进入 `engine.motion_intent.v4` 或 `engine.parameter_plan.v3`。
- 第一阶段不实现 3D 渲染或 3D 骨架重定向。
- 不把面部表情、口型或语音合成职责交给 ARDY。
- 不在未经模型实机校准的情况下启用 Mk6 目前 Profile 标记为 `debug` 的轴。
- 不以 C++ Native Runtime 作为 TS/Adapter 新链路的接口依据。

## 2. 当前基线

### 2.1 现有稳定链路

现有生产链路保持原样：

```text
Persona / 动作 Provider
  -> engine.motion_intent.v4
  -> Python MotionPlanService
  -> engine.parameter_plan.v3
  -> output.segment.v8
  -> Electron ModelEngine / ActiveParameterMixer
  -> Cubism Live2D
```

现有链路继续负责对话段中的动作生成、表情和播放关联。新链路不替换它的编译器、协议或生命周期。

### 2.2 ARDY 接口与运行边界

ARDY 模型和 CLI 在运行 ARDY 的 Windows 主机上。Windows 服务负责持有常驻 `ardy-cli.exe`，并通过长连接和 FIFO 队列向 Linux Adapter 提供生成请求：

- Adapter 发送带 `request_id`、`history` 的英文动作提示词；服务按入队顺序回传 `motion.ready`、`motion.chunk` 和 `motion.completed`。
- 服务把 CLI 的 JSONL 输出封装为 WebSocket 消息；CLI 本身没有逐请求 ID，因此服务端使用一个有界 FIFO 队列，并只允许一个 CLI 生成任务进入执行态。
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
| B · P1 | 两个连接能拿到同一个起始帧，握手后还可能换进程 | Windows 服务使用单一 FIFO worker 串行占用 CLI，`motion.ready` 在真正出队并准备好 session 后发送；Adapter 复用长连接并按请求 ID 接收结果。队列满时明确返回 `ardy_service_queue_full`；两端拒绝 `quit`、`exit` |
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

ardy_body：本段最终台词
  ├─ 文本 + TTS 音频与口型准备 ──────────────────────────┐
  └─ 一次独立表达请求 ┬─ 面部步骤 → 面部计划 ────────────┤
                      └─ 英文提示 → ARDY → Profile 轨迹 ─┘
  同段材料备齐 → 桌面预检 → 同一次起播 → 按本段音频时钟采样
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

这里有两类独立的 WebSocket 连接：Adapter 到 ARDY 服务复用一条长连接，Adapter 到 Electron 仍复用桌面连接。`ag99.ardy_motion_service.v2` 的 `motion.completed` 只表示本次生成完成；桌面 `ok` 只表示接受播放。两个回执都不能证明最后一帧已经呈现。`bind_current_client_sender()` 防止跨连接发送，生成任务的取消由 Adapter 单独负责。

#### 1A.1 服务连接与数据规范化

- Windows ARDY 服务负责 CLI 启停、stdin/stdout、stderr 采集、模型驻留、超时和异常恢复；Linux Adapter 不再保存 Windows 可执行文件或模型目录，也不启动 ARDY 子进程。
- Adapter 通过独立 WebSocket 客户端请求生成；客户端内部使用单消费者 FIFO 队列并复用长连接，服务端也使用有界 FIFO 队列。
- 服务对没有请求身份的 CLI JSONL 输出执行单飞，并在 WebSocket 层补充 request/session/frame 身份；`history=isolated` 只重置 CLI 会话，不重复建立 WebSocket。
- Adapter 在网络边界一次校验 schema、帧号、帧数、FPS、关节布局、数组尺寸、有限数值与接触标记。归一化器消费 `ValidatedArdyChunk`，不再重复扫描整个窗口。
- 当前目标是由 Adapter 把已验证 Core27 转成 `engine.motion_intent.v4` 语义步骤；不再让正式对话发送独立身体参数轨迹。原始 Core27 数组不发给渲染器。

#### 1A.2 中性骨骼动作表示

在 ARDY chunk 和渲染目标之间增加一个内部规范化表示。当前实现使用 `ag99.body_motion_features.v2`，表达头部与躯干的六个合成旋转特征、`Spine` 至 `Spine3` 的逐节旋转特征、采样帧率和帧数；它不包含 Cubism 参数 ID，也不绑定某个 Live2D 模型。六轴继续由累计骨骼朝向计算，保持现有播放映射；逐节特征按各关节相对首帧的局部旋转保留脊柱弯曲分布，并提供逐轴首值和峰值诊断。当前播放仍只下发六轴，逐节特征尚未驱动模型参数，后续由 Profile 映射阶段决定如何使用。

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
- 当前代码使用 `100°` 作为 ARDY 源角度的统一满量程参考，并把输入整体映射到 Profile 轴的语义范围；`angle_mapping_scale` 在此之前调整源角度斜率，超过满量程后才按语义范围限幅。它不是 ModelEngine 的最终动作强度倍率，两者属于不同阶段。
- Mk6 的 ARDY 映射单独保存在 `model_profiles/Mk6_1.0.json` 的 `ardy_body_mapping`。分轴倍率在角度归一化和 Semantic Axis Profile 参数换算之前生效，与桌面端 Model Engine 的最终动作强度倍率分属不同阶段；头身协同比例也由这里配置。当前分轴倍率均为 `1.0`、头身协同比例为 `0.0`，只是保持现有行为的安全基线，尚未经过 Mk6 实机校准。
- 头身协同不得凭骨骼结构或单个示例动作推定。实机预览确认头部动作是否应带动身体后，再逐轴调整 `body_pitch_from_head_pitch`；否则维持 `0.0`。每次校准记录输入特征、Profile revision、映射值和可见结果，避免把全局倍率与模型专属映射混为一谈。
- 动作方向与最终幅度必须通过 Mk6 实机预览确认；不能仅凭骨骼名称或“看起来合理”的常量推断。阶段 1A 验收记录中应注明实际观察到的方向、幅度和需要调整的轴。

#### 1A.4 独立预览与低层融合（历史）

- Motion Lab 手动预览仍使用独立 `engine.body_motion_track.v1` track/state owner 和独立诊断协议；它不属于正式对话输出。
- 预览按 ARDY chunk 的 `fps` 和帧索引推进，时长由诊断轨迹时间轴确定。
- 预览 track 的每个值最终也必须作为参数贡献进入 `ActiveParameterMixer`，不能直接写入 Cubism Core。
- 正式对话不使用这条 track 播放器；它由 `engine.motion_intent.v4` → `MotionPlanService` → `engine.parameter_plan.v3` 链路负责。

**阶段 1A 验收：**

- 用户可以单独发起 ARDY 动作验证，不需修改或启用旧链路。
- 当前 Mk6 的动作由实际选中的 Profile 决定，Profile 未开放的参数不被驱动。
- 单次预览按 20 FPS 播放 40 帧，约 2 秒后进入 160 ms 释放，不能倒放或停在末帧。服务帧号递增与视觉跨窗连续分别验收；1A 只播放单窗。
- ARDY 服务失败不会使 Live2D 主渲染停止。
- 用户能看出至少两种 ARDY 提示词在 Mk6 上产生不同且合理的身体表现。

以上是实机验收条件。源码已接通启动、混合和释放路径；视觉效果与终态需看真实 Mk6。

### 阶段 1B：可选择的对话混合链路

阶段 1B 的源码集成已完成；在真实环境验收前仍保持实验状态和 `legacy` 默认值。

**目标：** 让用户在旧链路和新链路间切换；新模式下大模型负责面部表达，ARDY 负责身体动作。

**首版以一个回复段为单位，生成可以并行，播放必须等该段备齐。** 复用文本和 TTS 生成能力。先完成本段台词、语音、面部和身体动作准备，再让桌面一次放行，字幕、首音、口型、表情和身体共享段时间零点。不等整轮后续段，不在本段播到一半时挂入新动作。

1. 新模式的动作/表达请求提供一份清晰的面部表情意图，以及 ARDY 可执行的简短英文身体动作提示词。
2. 面部表达由大模型请求产生，输出字段只涉及当前 Profile 支持的面部表达能力。
3. 身体动作提示词交给 Windows ARDY 服务，得到 Core27 chunk 后在 Adapter 内归一化为语义身体轴，再与面部步骤合并成 `engine.motion_intent.v4`。
4. 两者通过同一对话/Persona 分段身份和播放时钟关联，之后共用 `MotionPlanService`、`engine.parameter_plan.v3` 和参数混合器。

实现复用独立动作 Provider 的流式文本读取和上下文构造，但使用独立 JSON 解析与面部编译入口。旧链路 Prompt、数组解析器和 MotionPlanService 行为保持不变。

新模式中的身体轴和面部轴必须分区，避免两个生成器向同一参数写值。若 Profile 中无法证明某轴属于哪一侧，则先排除该轴，等待实际模型校准。

<a id="segment-start"></a>

#### 1B.1 当前源码接入边界（2026-12-27）

- `ArdyDialogue` 在 `OLVPetPlatformEvent` 创建时捕获当前模式与 Profile/设置快照；Persona 完整结果路径按段身份发起一次表达请求，并把每段身体和面部结果分别结算。TTS 绑定按 `turn_id + persona_result_id + segment_index + message_id` 对应。
- ARDY 与 legacy 都通过 `output.segment.v8` 的既有 `motion` slot 交付编译结果。ARDY 不再使用独立身体 slot；两种模式共用 `MotionPlanService` 与 `engine.parameter_plan.v3`。
- `TurnPlaybackSessionStore` 以 `(turn_id, message_id)` 原子提交整段。所有实际请求的材料结算后才发出完整段；桌面验证音频、Profile 和 `engine.parameter_plan.v3`，再交给现有 `PlaybackTimelineRuntime`。参数动作与口型、语音等贡献沿用同段音频时间轴，不另建 ARDY 播放时间轴。
- 首版只覆盖普通带音频 Persona 段、一个 40 帧/20 FPS 的 ARDY 输入窗口。生成等待发生在起播前；例如 1.5 秒语音额外等待动作 1.2 秒，起播后仍从第 0 帧播放完整 1.5 秒语音。40 帧是服务输入窗口，不是正式段的固定播放时长。
- Windows 服务使用 `ag99.ardy_motion_service.v2`。客户端在每个 `motion.generate` 请求中声明 `history=isolated` 或 `continuous`；服务按 FIFO 出队后回传 `motion.ready`，必要时重置 CLI，但不重复建立 WebSocket。目标机器是否运行该版本仍须实测。
- 身体失败只结束身体表现，不阻断文本、音频或合法面部计划。暂停、音频终态和中断由同段时间轴管理；目标模型切换、Profile 更新和断连仍列入实机验收。

**模式失败规则：**

- `legacy` 模式完全不启动 ARDY。
- `ardy_body` 只等待本段实际请求的材料。`body_prompt=null`、`face_steps=[]` 分别代表明确无需身体、表情。生成中不能伪装成缺省。只有明确失败或既定超时终止后才可按失败规则释放其余已就绪材料；记录 request/segment 身份与原因，忽略之后的结果。打断或替换则丢弃未播段。
- 不在后台静默切回旧身体动作。用户可显式切回 `legacy`。
- 默认模式保持 `legacy`，直到用户完成实机验收并主动选择 `ardy_body`。

**阶段 1B 验收：**

- 两种模式可以明确切换，旧模式行为与当前基线一致。
- 新模式下身体动作由 ARDY Core27 经 Adapter 转成语义意图，表情来自大模型；二者随后共用标准参数计划，口型继续由语音链路驱动。
- 分别让 TTS 和动作最后就绪：两种顺序都不提前显示该段回复或出声，备齐后只起播一次。等待中打断不会起播，暂停时不推进动作帧。
- 身体动作与同一回复段关联，没有跨 Turn、跨 Persona segment 或迟到结果串用。
- 用户打断、断连、Profile 更新、ARDY 服务重启后都不会留下已终止动作。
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
| ARDY Windows 服务 | Windows 独立进程 | 持有模型与常驻 CLI，管理 FIFO 队列、单飞请求、JSONL 边界和进程终态 |
| ARDY service client | Python Adapter | 管理 FIFO 请求队列、长连接、请求身份、超时、协议校验和 chunk 边界 |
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
- 对话中对本段台词并行准备 TTS 和表达；表达结果决定是否请求 ARDY。慢分支影响起播前等待，不消耗播放时间。提前放音再追帧留作未来单独评估。
- 队列必须有界；同一 ARDY session 仍按单飞顺序处理。用户打断时，要明确丢弃尚未交付的 chunk 或等待当前生成结束后停止，不允许迟到动作重新开启已结束的播放。
- 不做无证据的 GPU 缓存或预热复杂化。先记录模型冷启动和稳态生成耗时，再根据实际体验决定预生成/缓存策略。

<a id="next"></a>

## 8. 下一步：实机联调

### 8.1 一次请求如何定位

- Windows 日志 `ARDY queued request started` 和 `ARDY sent`：同一 `request_id`、session、起始帧。连接成功、`service.ready` 只证明服务接受连接并公布队列能力，第一条真实动作返回才说明模型完成过推理。
- Linux 日志 `ARDY preview generated`：核对同一 ID 的模型、revision、起始帧、通道数、耗时。没有该行时先看 `ARDY preview result` 的拒绝原因；设置或目标在准入前无效则看 Web 提示。
- `ARDY preview result ... desktop_accepted`：Electron 已接受轨迹。若模型没动，检查当前 Profile 绑定和画面，不重复调整生成服务。`body_motion_track_profile_mismatch` 应先刷新平台和 Profile；`body_motion_preview_expired` 要核对两台机器时间。

### 8.2 实机验收清单（用户执行）

| 顺序 | 操作 | 通过条件 |
| --- | --- | --- |
| 1. 冷启动 | Windows 服务重启后，从 Linux Adapter 所在平台发出第一条预览 | 区分监听、进程创建、模型首窗完成、桌面接收和可见动作；记录首窗耗时 |
| 2. 连续三次 | 依次发送 `A person nods gently.`、`A person turns their upper body to the left.`、`A person tilts their head to the right.`，每次等上一条释放 | 同一新 session、无其他请求时起点为 0/40/80，每窗 40 帧；至少两种动作可分辨。记录方向、幅度、是否卡住和稳态耗时 |
| 3. 排队与恢复 | 同一长连接连续提交，并让两个独立连接交错提交；生成中关闭其中一条连接；重启服务后再生成一个窗口 | 返回顺序与入队顺序一致、session 帧起点不重复；断开的请求取消并清理 CLI，另一连接及后续请求可恢复；队列满时明确失败 |
| 4. 预览失效 | 生成中断开并重连桌面、禁用或换地址；播放中输入文本或换 Profile | 旧结果不补播、不串模型；重连后无需等原超时即可再次请求，普通手动预览不被长期占用 |
| 5. 基线保护 | 关闭 Windows 服务，分别操作预览和一次正常对话 | 预览明确报错；正常回复、声音、口型与原动作继续工作，普通对话不请求 ARDY |

每次记录：两端版本、模型与 Profile revision、请求 ID、session/起点、生成耗时、桌面回执、可见效果与释放结果。没有观察到的项留空。若握手成功但动作不可见，按“收到有效 chunk → 有效绑定 → 桌面接受 → 混合器实际贡献”定位，不以 Web 成功提示替代画面。

### 8.3 本轮现场记录

环境：AG99live 提交 ______，服务提交 ______，CLI 构建 / 设备 ______，模型目录 ______，Mk6 Profile ID / revision / source hash ______。下表只填真实结果；未执行或缺日志的项目标为待确认。CLI 的历史样本不填入本表。

| 场景 | 请求 ID、session、起点 | Windows 生成 / Adapter 收到并映射（ms） | 接纳或错误原因 | 画面、收势及恢复 | 结论 |
| --- | --- | --- | --- | --- | --- |
| 手动扭头（2026-12-27 用户反馈） | 未提供 | 未提供 | 未提供回执 | 可见转头；方向、幅度及收势待核对 | 单动作可行；未验证对话同步 |
| 冷启动点头 | — | — | — | — | 待反馈 |
| 热机转身、歪头 | — | — | — | — | 待反馈 |
| 连续约 10 次，重复相同提示词 | — | — | — | — | 待反馈 |
| 并发、断开、重启后再请求 | — | — | — | — | 待反馈 |
| 输入打断、换配置或 Profile | — | — | — | — | 待反馈 |
| 关闭服务后普通对话 | — | — | — | — | 待反馈 |

两个 `elapsed_ms` 起止点不同且区间重叠，不相加。Windows 记录服务端处理到发出结果，Adapter 从预览任务开始计到重定向完成；两者都不是画面首动延迟。冷热分开记录。对话阶段分别测本段备齐前的等待、备齐到实际首音的耗时、起播后各轨道的时间偏差。

<a id="decision"></a>

### 8.4 收到反馈后只推进对应的一步

| 首个未通过的环节 | 优先排查 / 修改范围 | 复验通过条件 |
| --- | --- | --- |
| 服务未生成或无法连续返回 | 服务 CLI、加载依赖、单请求占用、断连后的进程重建；再核对 `service_client.py` 的协议身份 | 同一会话帧号不倒退；忙请求不抢窗；新会话可恢复 |
| 有 chunk，未映射或未接纳 | `preview.py`、Profile 快照、服务和桌面的帧校验、连接与过期时间 | 同一请求可交付；失效请求被拒绝且不补播 |
| 已接纳，但不动、反向、动作太小或回弹 | 对照首帧参考与六轴变化 → `retargeter.py` 的方向、范围、权重 → 桌面实际参数贡献。固定相同输入，逐层调整 | 至少两种动作可重复辨识、方向正确、结束自然；不开放 `debug` 轴，不在 TS 重做映射 |
| 能动但每次都慢、抢占对话或残留旧姿态 | 分开查冷启动、服务生成和桌面释放；先修打断、重连与资源占用 | 普通对话能立即接管，服务故障不影响原链路。未定位前不加并发池或预热层 |
| 以上通过且用户认可 Mk6 | 记录复现条件与结论，进入下方 1B | 只开放单窗口对话试验；跨窗与 3D 仍不启动 |

<a id="implementation"></a>

### 8.5 1B 集成完成后的验收顺序

实现清单与分工见[26 号并行开发与集成记录](26-ARDY分段同步起播/00-并行开发与集成.md)。当前不再把链路选择、面部编译或身体轨迹接线列为未实现项；下一步由用户按 26 号文档执行实机验收。

| 顺序 | 用户验收 | 通过条件 |
| --- | --- | --- |
| 1 | 默认 `legacy` 正常对话；切到 `ardy_body` 后发起普通带音频回复 | legacy 不发 ARDY 请求；新模式每段最多一次表达请求与一次身体请求 |
| 2 | 分别让 TTS、表达/ARDY 材料先后完成 | 未备齐不显示/播放；备齐后首音、字幕、口型、面部与身体从同一段起点播放 |
| 3 | 暂停、等待中打断、播放中打断、Profile/模型切换 | 暂停时轨迹不推进；失效段不复活、不串模型，身体失败不阻断文字和音频 |
| 4 | 停止 Windows ARDY 服务后发起新模式回复，再切回 `legacy` | 失败有明确终态且核心回复可用；切回 legacy 后不再发 ARDY 请求 |

当前首版不支持 OLV、多窗拼接和无音频身体动作。只有单段验收通过后，才评估长语音多窗连续性。

1B 通过真实 TTS 同步验收后再评估阶段 2。未来 3D 在[已校验的骨骼窗口处分支](20-2D与3D模型运行时切换计划.md#ardy)，不从六轴轨迹反推骨架。

## 9. 风险与回退

| 风险 | 影响 | 处理 |
| --- | --- | --- |
| ARDY 身体动作生成结果不稳定 | 新模式动作质量不达标 | 旧链路继续作为默认和可切回路径；阶段 0 不通过则停止接入 |
| Core27 到 Live2D 的坐标/角度语义不清 | 动作反向、夸张或无效 | 先建立可解释特征和 Mk6 校准；不通过预览不进入对话模式 |
| 两条动作链同时控制同一参数 | 身体抖动或两套表现互相覆盖 | 组合根只准入一条身体动作链；轴集合必须做所有权检查 |
| ARDY 生成延迟或服务退出 | 起播等待加长，失败时缺少身体动作 | 段内有限等待，失败明确结算；校验 segment/Profile 身份，不补播 |
| Profile 切换期间存在旧轨迹 | 错误模型参数被写入 | profile id/revision 校验并清除旧 track |
| 新协议影响当前协议 | 旧链路回归 | 新增独立 schema 和 handler；旧 schema、`MotionPlanService` 及默认路径不改 |
| 阶段 2 流式对话结构复杂 | 回复延迟或段身份错误 | 阶段 2 单独审查和验收；不提前改写阶段 1 与旧链路 |

**当前 1B**：将 `ardy_motion.dialogue_mode` 切回 `legacy` 并保存；关闭 `ardy_motion.enabled` 只会停止动作实验室预览，不代替对话模式切换。需要释放显存时，在 Windows 停止独立服务。新模式保持实验性，直到用户完成真实 TTS、Mk6 与服务端联合验收。

## 10. 已核实的实现边界与剩余风险

1. 新模式当前只接入 Persona 完整结果路径；OLV 段流在 ARDY 对话模式下关闭。
2. 表达请求只解析一个完整 JSON 对象，返回 `body_prompt` 与 `face_steps`，不进入旧数组前缀解析器或旧训练样本记录。
4. WebSocket 单连接归属下，控制页面请求如何把动作结果交给 Live2D 渲染端。**已确认：** 页面调用 Adapter HTTP API；Adapter 通过 `bind_current_client_sender()` 把结果发送给当时的桌面连接，并在发送前确认连接仍是当前连接。
5. 当前 selected Semantic Axis Profile 如何同步到桌面，以及 Profile 更新时的 revision 行为。
6. 新模式身体轴由 ARDY 轨迹持有，面部计划排除身体与口型参数；混合器按当前身体轨迹参数 ID 屏蔽冲突贡献。实际模型参数所有权仍需在 Mk6 验收。
7. 核对 Linux 当前选中 Mk6 的 `primary`/`hint`、有效绑定、方向和实测幅度，不能直接沿用 Windows 副本的 revision 或参数表。

如果任一身份或渲染端路由无法从源码证明，先修订新链路契约，不通过宽泛 fallback 或时间猜测补齐。

## 11. 本次审阅证据

- **已核对**：服务与客户端的协议、chunk schema、40 帧、20 FPS、512 字符限制一致。用 uv / Python 3.12 对照本机 `models/fp16`、`models/int8` 的 `model.json`，关节名称、次序及父子关系均与当前 Core27 定义一致。未由此推断角度符号、坐标系或视觉效果。
- **静态检查通过**：Python 3.12 源码编译、Ruff、插件结构和协议清单检查、renderer 与 WebSDK 类型检查。已重建控制页，并沿 HTML 引用核对新预览请求、服务设置和错误提示。此前的 `pre_action` 测试不计作 ARDY 验证。
- **现场证据**：用户反馈可见扭头动作。其余场景按第 8 节分别验收；本轮文档审阅没有运行模型或实机链路。
