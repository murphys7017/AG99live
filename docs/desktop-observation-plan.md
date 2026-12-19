# AG99live 桌面变化观察计划

状态：截图采集与 Core 快照发布由 AG99live Adapter 实现；独立 `astrbot_plugin_ag99_desktop_awareness` 订阅快照、完成变化比较并提交 `desktop_changed`。源码链路已接通。截图采集按配置间隔持续运行，不随对话忙碌暂停；`desktop_changed` 已启用 Core 的 `cancel_on_user_input`，同一 Personal Runtime 收到真实用户输入时会撤销待处理或正在评估的对应事实。目标环境的截图、Personal Policy、对话优先级和实际表达仍待联合验收。

## 目标与边界
桌面截图采集由 AG99live 所有；AG99live 通过 `DesktopCaptureRuntime` 提供截图和连接能力信息，AstrBot Core 的 `SnapshotHub` 负责缓存、版本管理和发布桌面状态。画面变化比较、返回检测和 Observation 提交由 `astrbot_plugin_ag99_desktop_awareness` 所有。当前前端截图请求/结果仍是 AG99live 内部采集协议，观察消费者不直接发起截图请求。
画面比较不调用模型、不提取文字、不分析具体内容或推断用户状态。是否主动说话仍由现有 Personal Policy 决定，策略模型继续使用本体配置。Windows 通知另作事件源，本轮不接入。

AG99live 将截图作为 Core 附件提交，并通过 AstrBot Core 的公开 `Context.get_snapshot_hub()` 发布
`kind=desktop_state`、`source_id=ag99live.desktop` 的当前快照。快照按平台作用域保存，包含连接代际、能力、最新帧引用和 Presence；Core 负责短期帧缓存，其他插件订阅或读取快照，不向 AG99live 发送重复截图命令。
读取时必须带对应平台的 `SnapshotScope`，不提供跨平台的无作用域状态枚举。
画面变化 Observation 只携带短期帧引用、修订号和连接代际；Personal 构建视觉策略请求时才解析当前引用并把图片放入该次 `ProviderRequest`，不会把原始 JPEG 写入 Observation 或普通对话历史。
AG99 的 Prompt Memory Collector 也使用同一 Hub 发布本轮记忆快照；两者只共享 envelope、作用域和读取边界，具体 payload 仍由各自领域服务维护。

## 当前链路
AG99live DesktopCaptureRuntime → Core SnapshotHub/FrameStore → `astrbot_plugin_ag99_desktop_awareness` 订阅或读取帧并建立基准 → 分块 SSIM/颜色差比较 → 达到用户阈值 → 插件提交 desktop_changed → 现有收件箱/忙碌检查/安静时段/策略决策 → Persona/语音/动作。
请求与结果以 request_id 关联，不创建聊天 Turn。截图通过 AG99 二进制帧协议的类型 3 以最多 32 KiB 的 JPEG 分块回传，图片仅在 AG99live、Core 和桌面感知插件的受控短期链路中以原始字节保留，不进入普通历史；需要作为对话输入时才由 Adapter 写入临时 JPEG 文件。是否交给视觉 Provider 由 Personal Policy 和当前 Provider 能力决定。Electron 能力声明使用 ag99live.desktop_observation.v2；桌面端只负责采集和回传。

## 纯数学判断
- 将每帧缩放为192×108 RGB，划分为144个12×12区域。
- 每个区域按RGB通道计算均值、总体方差和协方差，计算分块SSIM，C1=(0.01×255)²、C2=(0.03×255)²。
- 区域的通道平均SSIM低于0.85，且平均绝对颜色差达到12/255，才计为变化区域；颜色差条件抑制低纹理区域的小噪声。
- 变化区域数/总区域数×100为面积估计，达到 changed_area_threshold_percent 才提交事实。这不是精确的变化像素比例；不分析变化是否值得搭话。
- 不做桌宠遮罩，允许漏掉小通知/弹窗及微动作。均匀亮度偏移可比原始像素差更稳定，但不保证所有亮度变化都会被忽略。

## 参数与生命周期
AG99live Adapter 的截图采集默认关闭，采样默认30秒（最低10秒）；独立桌面感知插件的变化比较默认配置为开启，但没有 Adapter 采集帧时不会产生事实。面积阈值默认15%（1～100），事实有效期默认60秒。保留现有用户阈值，不自动改回50%；新旧算法的面积数值不能直接等同，需要真实桌面校准。
移除画面比较 provider_id、timeout_seconds 配置和模型解析路径。旧持久化配置即使残留这两个字段，也不再读取；不改用户的其他模型、安静时段或主动策略设置。
每个连接串行比较，不积压截图。断连/连接替换、关闭、采样参数变更、插件卸载取消任务并清除基准，重连首帧不发事件。比较在线程执行，完成后复核连接身份与有效期；失败不按变化处理。
截图有两层逻辑超时：桌面端截图操作在10秒后返回失败，Adapter 的请求 broker 最长等待12秒。桌面端的自动观察采集在超时后暂停，直到前台截图成功或尚未被新请求取代的原生 IPC 晚到完成；晚到图不会作为观察结果复用。Electron 截图 IPC 没有强制取消接口，超时只结束上层等待。
有效期从本机单调时钟的截图请求起点计算，覆盖采样、数学比对和提交等待；Core Sensor在提交入口固定过期时间。已入队事实遵循Core TTL，关闭采样不撤回。

## 当前对话优先级与事实撤销边界
AG99live Adapter 的 `DesktopCaptureRuntime` 在截图采集启用、客户端连接且声明能力后，按 `interval_seconds` 周期请求截图。该采集任务不读取 `TurnCoordinator.observation_window`，因此文字输入、PTT、VAD、处理中 Turn 和未完成播放都不会暂停截图。`ConversationObservationWindow` 当前用于 Adapter 的被动动作链路，不是桌面截图采集门控。

`astrbot_plugin_ag99_desktop_awareness` 对每个新帧更新比较基准，并在变化面积达到阈值时提交短期 `desktop_changed`。Personal Runtime Gate 在事实评估时会检查运行时是否忙碌，并可暂缓批次；这不等同于采集暂停。`desktop_changed` 标记为 `cancel_on_user_input`，同一 Personal Runtime 的真实用户输入会撤销收件箱及当前评估批次中的对应事实。

Sensor 的通用 `cancel_event` 由事实来源提供；`cancel_on_user_input` 则由 Core Personal Runtime 在同一运行时收到真实用户输入时处理。桌面变化来源在新的合格变化事实替换旧事实时撤销旧信号，连接断开或插件停止时也会清理相关状态。用户输入撤销的是尚待处理或正在评估的事实，不会暂停截图采集，也不能撤回已发出的表达。

返回电脑来源读取 Electron 的锁屏、休眠和本机输入空闲状态。返回候选只有在恢复本机输入后经过确认才产生；来源本身不监听 AstrBot 的文字消息、PTT 或 VAD。`desktop_returned` 同样启用 `cancel_on_user_input`，同一 Personal Runtime 收到真实用户输入时由 Core 撤销待处理或正在评估的对应事实。返回事实仍受剩余有效期限制，用户输入也不会撤回已发出的表达。

目标环境仍需联合验收用户输入与桌面 Observation 的先后时序、事实撤销、Gate/Policy 终态及实际输出；此前的边界验证记录属于历史验证，不覆盖当前完整运行链路。

## 历史本地验证记录（2026-10-19 及后续提交前）

以下检查记录对应当时的源码、部署文件和边界验证，不证明当前运行进程已经加载相同版本，也不代表真实桌面与主动表达已验收。

修改模块Ruff、编译与配置结构检查通过。公开比较函数的合成图片检查：小局部变化1.39%，大面积变化68.75%，相同布局整体变亮32色阶为0%；相同图片为0%。本机包含JPEG编码的单次检查约3～4毫秒，这不是实际采样或主动语音延迟。
这些是插件侧分析边界，不代表真实桌面准确率或完整链路验收。Native 桌面仍需实现相同截图请求/结果协议、能力声明和超时释放；变化比较与返回检测属于桌面感知插件。
目标环境仍需验证：首帧无事件、小变化安静、大变化入队、断连清理、对话期间的 Gate/TTL 行为，以及 method=block_ssim 的面积/阈值/结果/耗时和 Personal Policy 日志。

## 配置命中与性能排查

桌面变化观察的“检测”和“表达”是两段独立链路。适配器配置的 `desktop_observation.enabled`、桌面端能力声明和 `personal_runtime_observation_targets` 只保证截图及 `desktop_changed` 事实能够进入 Runtime；实际命中的 AstrBot 配置档还必须启用 `personal_policy_enabled`，否则 Observation 会在策略入口前正常结束，不会生成 Persona、TTS 或 Live2D 表达。排查时应以事件实际命中的配置档为准，不要只看命令行配置副本。

日志阶段应连续出现：`desktop_observation.baseline`、`desktop_observation.area`、`desktop_observation.changed`、`Personal Runtime observation admitted`、`observation gate resolved` 和 `Personal Policy evaluation`。前两步确认采样与比较，Gate 确认事实准入，最后一步才确认策略模型实际参与；缺少最后一步通常是 Policy 未启用、Provider 不可用或调用被撤销。

性能边界：每个连接只保留一张基准图并串行比较，SSIM/颜色差在工作线程执行，不创建聊天 Turn，也不调用视觉模型。调低采样间隔会线性增加截图 IPC；调低面积阈值会增加 Observation 和 Policy 次数。优化时应先保持阈值不变，使用 `changed_percent`、`threshold_percent`、`elapsed_ms` 和 Policy 调用日志判断瓶颈，再调整采样频率或阈值。
已确认本次03:58～04:00三次旧算法事件均成功入队，但在Gate以 quiet_hours 暂停；用户自行调整安静时段，本轮不修改，也不将检测到变化视为必须说话。

2026-10-19 及后续的本地边界验证覆盖活动窗口 helper、Inbox 撤销、Sensor→Inbox 信号传递及 Action→Event 期限传递。当时的验证没有覆盖 `DesktopCaptureRuntime` 在忙碌时暂停采集，也没有覆盖新用户输入撤销 `desktop_changed`；后者现由 Core 的 `cancel_on_user_input` 处理。边界检查未调用真实策略模型，不代表真实语音打断、播放及异步 Provider 取消已验收。

当时补充的取消清理修正：PTT 准备与文字准备使用 `finally` 清理临时输入集合；恢复批次先过滤撤销事实，再合并新事实，瞬时来源替换或丢弃不结清其他材料版本。对应 Ruff/编译和公开 Inbox 检查通过，部署文件与源码核对一致；记录时尚未重启。此处不代表当前部署文件或运行进程状态。
