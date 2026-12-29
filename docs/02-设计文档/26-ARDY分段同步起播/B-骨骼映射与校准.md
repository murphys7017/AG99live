# B · ARDY 单窗身体生成、映射与校准（历史任务记录）

先读[共享约定](00-并行开发与集成.md)和[25 号第 4 节](../25-ARDY中文对话动作规划与Prompt草案.md)。本页记录身体预览与早期映射任务，当前正式对话只使用 27 号计划定义的语义意图链路。目标是把合法英文映射到当前 Profile 真正能表达的头身轨迹，独立排查生成和映射问题。

**可写**：仅 `adapter/motion/ardy/` 中的身体能力、映射与同窗诊断代码。服务客户端和手动预览优先直接复用。**不改**：Windows 服务、模型数据、Profile 格式、共享协议、设置、Persona、编译器和前端。服务历史无法隔离时交回阻塞项，不私自重启服务。

## 交付与步骤

1. `resolve_body_capabilities(profile)` 返回英文动作能力列表。与 [retargeter.py](../../../astrbot_plugin_ag99live_adapter/motion/ardy/retargeter.py) 共用绑定筛选：六轴范围内、角色 primary/hint、有效正权重、方向可证。不能根据模型名称猜有手臂；只有单个头部轴时不承诺转身。未校准方向先从对话能力中排除，手动预览仍可用于标定。
2. `generate_body_track(client, prompt, settings, profile, *, request_id)`：使用注入的客户端和配置，复用 `generate_one`、窗口校验及 `retarget_ardy_chunk`。返回 `engine.body_motion_track.v1`，仅供 Motion Lab 诊断预览；正式对话不能把它放入输出段，而应使用归一化特征构造 `engine.motion_intent.v4`。不发桌面事件，不创建第二条会话或重试队列，不吞取消。
3. 用同一个已校验的 Core27 窗口重复运行 [归一化](../../../astrbot_plugin_ag99live_adapter/motion/ardy/normalizer.py) 和重定向。保留首帧、六轴峰值和峰值帧、目标参数及触顶情况，优先用现有函数离线观察，不新增常驻记录。区分头相对胸椎、躯干世界旋转与画面镜像。
4. 有证据再按 Profile 分轴调整幅度和方向；无真实样本时保留现有参考值并报告待测项。不得同时翻转骨骼方向与绑定 invert。保留已校验的骨骼窗口作为未来 3D 的分支点。

## 独立检查

对同一份输入比较校准前后，记录 Profile 版本、提示词和峰值。验证无可写轴不产生轨迹，确认单窗为 20 FPS、40 帧。相同英文重新推理不算复用同窗。无骨骼样本时仅做 uv / Python 3.12 静态检查并注明缺口。交回能力列表、调用签名、同窗复核方法和待用户确认的左右方向。
