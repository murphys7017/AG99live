# 返回电脑后的主动互动

状态：Electron Presence 状态采集由 AG99live Adapter 负责，返回候选确认与 `desktop_returned` Observation 提交由 `astrbot_plugin_ag99_desktop_awareness` 负责。源码链路已接通；`desktop_returned` 已启用 Core 的 `cancel_on_user_input`，同一 Personal Runtime 收到真实用户输入时会撤销待处理或正在评估的对应事实。Windows 锁屏/休眠和实际表达仍需目标环境验收。

## 目标与边界
返回电脑检测由 `astrbot_plugin_ag99_desktop_awareness` 负责。AG99live 的 `desktop_presence_capture` 读取 Presence 并通过 `DesktopStateStore` 写入 AstrBot Core `SnapshotHub`；锁屏/休眠、输入空闲和确认参数属于采集端状态机，返回事实和 Observation Sensor 由桌面感知插件决定，Gate、Personal Policy、Persona、TTS 和动作策略继续由 Core 负责。桌面端不因返回检测新增本地模型请求。
返回检测和其他消费者通过 AstrBot Core 的 `Context.get_snapshot_hub()` 读取同一份
`desktop_state` 快照与帧引用，不重复向桌面端请求截图。

## 检测规则
Electron主进程使用powerMonitor的lock/unlock、suspend/resume及系统空闲时间。状态机保留在主进程，渲染窗口不拥有离开状态。活动样本首次读取只建立基线；初次就已空闲/锁屏的周期不补欢迎。新的连接监视身份或检测参数变更会重建基线，旧返回不重放。

| 来源 | 形成候选 | 确认 |
| --- | --- | --- |
| 锁屏/休眠 | 持续至少minimum_away_seconds，默认60秒，之后恢复输入 | 默认3秒后仍有新的输入 |
| 普通输入空闲 | 达到idle_after_seconds，默认300秒，之后恢复输入 | 同样确认；仅说明恢复操作，不断言身体离开 |

空闲时间为整数秒：确认时推算的最后输入时间须比首次候选至少前进1.5秒，且当前空闲不超过2秒；确认窗口默认3秒（可配置3～10秒），15秒未确认丢弃。一碰鼠标之后空闲时间持续增长、自动唤醒后无人输入，都不能满足该条件。最短锁屏可配置10～3600秒，输入空闲30～3600秒，便于测试与实际校准。

每个已确认周期递增序号，形成唯一事件。unlock、resume 和 input_resumed 三种依据保留区分。Presence 快照会短暂保留最近一次返回及其年龄，用于传输后按剩余 TTL 提交事实；后续本机输入不会为该返回事件创建新序号。监视状态只保存在 Electron 主进程内存，不写用户历史。

## 传输与会话
配套前端协商 `ag99live.desktop_presence.v1` 能力；Adapter 的 `desktop_presence_capture.enabled` 开启后，独立请求/结果消息无 chat turn，每个连接按 `poll_interval_seconds` 串行读取；5秒逻辑截止，前端限制一个在途 IPC，迟到旧连接结果不发送给新连接。桌面感知插件只订阅 Core `desktop_state`，不再向 Adapter 发起 Presence 请求。
身份包含连接代次、client_uid和主进程boot_id；断连、配置变化或插件卸载取消任务，接收侧首个快照只对齐序号，之后只消费递增的新事件，不因WebSocket重连产生欢迎。检测监视身份在同一已启用平台/客户端配置下跨普通断线保留，因此Electron主进程已记录的休眠可以在唤醒重连后继续等待新的实际输入确认；不会重放先前已经确认的返回。禁用来源、改变配置、客户端或插件重新加载会创建新监视身份，重建基线。
准入使用基础AstrMessageEvent检查同一会话权限，不创建交互轮次，也不每秒运行适配器输出配置或动作接线。失败/未知状态不按返回处理，并撤销尚未完成的旧机会。

## 主动表达与优先级
每个返回事件最多向 Sensor 提交一次事实。返回候选来自 Windows Presence；来源本身不监听 AstrBot 文字输入、PTT 或 VAD。提交后，Personal Runtime Gate 会检查会话忙碌状态；忙碌时事实可能暂缓，且仍受不超过 30 秒的剩余 TTL 限制。同一 Personal Runtime 收到真实用户输入时，Core 会根据 `cancel_on_user_input` 撤销待处理或正在评估的对应事实。本来源不等待数学桌面观察的采样间隔。
提交的模型材料只有自然语言事实说明和无输入持续秒数，不携带boot_id、序号、请求ID等诊断标识。策略仍使用用户已有模型配置，决定忽略、观察、表达或延后；最终语音和动作经统一Persona输出，未增加纯动作策略类型。
独立的返回机会冷却默认15分钟（0～86400秒可配），按平台/客户端计算，从机会提交尝试开始计时；即使Policy选择安静，同周期也不重试。该冷却为进程内状态。单条事实有效期30秒，含快照年龄、传输及后续等待，不补播过期欢迎。Policy延后仍服从该期限；一个机会不等于固定只调用一次策略。
提交时附带独立撤销信号。来源关闭、客户端断连、插件停止和新的返回事件替换旧机会会清理相关状态；Core 另按 `cancel_on_user_input` 处理同一 Personal Runtime 的新用户输入。已发送片段无法追回，既有播放打断机制继续负责。

## 历史验证与加载状态
此前的前端类型检查、Electron 构建、Python Ruff/编译检查，以及公开状态机与协议边界检查记录在项目历史中。合成时钟样例只证明状态规则，不等价于真实 Windows 事件和语音链路验收。
此前状态机边界结果：锁屏后持续输入产生一次 unlock，普通空闲恢复形成 input_resumed；单次碰鼠标及确认超时不产生返回，切换监视身份不重放旧事件。后续修正覆盖休眠状态轮询、合法结果信封、携带 chat turn 的拒绝路径和非法状态；renderer/WebSDK/node 类型检查、Electron 构建及插件结构检查通过。
2026-10-20 曾复核原生 IPC、重连基线、会话准入、输入撤销及 Sensor 提交链路，并修正返回结果携带 chat turn 时的错误分类。相关记录是当时的实现和验证情况，不代表当前运行环境已加载该版本。

需要配套加载新Electron主进程/预加载/渲染端与适配器。既有可撤销Sensor接口也必须已经通过完整AstrBot重启加载。默认不开启、不替用户锁屏/休眠、不自动重启；真实系统事件和主动语音/动作验收仍待进行。

真实验收：
1. 启用返回互动及已有Personal Policy，确认测试不在安静时段。
2. 锁屏至少60秒，解锁后持续操作3～5秒；观察inactive→confirming→active、candidate、submitted和Policy Gate日志。策略允许时，经现有语音/动作表达；不要求每次必说。
3. 再次短暂锁屏或同一周期持续操作，不应重复产生欢迎。
4. 空闲至少5分钟后只碰一下鼠标，不应直接触发；持续恢复操作可形成input_resumed机会。
5. 返回事实提交后，在 30 秒有效期内先发起对话，记录用户输入是否撤销待处理或正在评估的事实，并核验 Gate、TTL 与输出终态。重连和首次启动不补发旧返回，正常对话由 Personal Runtime Gate 优先处理。

触摸回应、对话事项跟进和独立纯动作主动策略不在本轮范围。
