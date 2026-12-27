# ModelEngine 边界与分层设计

## 定位

ModelEngine 是桌面端参数计划校验、播放交接与动作生命周期边界。动作语义到参数计划的生产编译由 Python Adapter 的 `MotionPlanService` 唯一负责；ModelEngine 不再编译语义动作或组合素材。

```text
engine.motion_intent.v4 / selected material recipe
  -> Adapter MotionPlanService
  -> Profile binding, constraints, timing and speech pose
  -> engine.parameter_plan.v3
  -> Electron schema and model/Profile identity validation
  -> PlaybackTimeline clock
  -> Live2D runtime
```

## 输入与输出

| 输入 | 输出 |
| --- | --- |
| Adapter 下发的 `engine.parameter_plan.v3` 或 `motion_resource_id` | 已校验计划或预检通过的 motion resource。 |
| 当前模型/Profile、播放时钟和动作生命周期事实 | 计划身份校验、时钟绑定、播放状态和可观测终态。 |
| Motion Lab 重放请求 | 原样重放已编译计划，复用桌面执行路径，不创建实验室专用播放器。 |

ModelEngine 不接收原始 Persona 文本，不修改后端输出，不读取 WebSocket 消息，也不创建第二个播放时钟。

**独立身体预览的例外边界**：`model-engine/bodyMotionTrack.ts` 是纯校验函数所在位置，不代表轨迹走常规 ModelEngine 计划入口。桌面组合层检查空闲状态和 Profile，取消普通手动预览，再经 `Live2dRuntimePort` 提交独立的 `body_motion` 参数贡献。它既不创建回复段，也不借用音频播放时钟。见[动作链路](../01-架构与结构/03-前后端动作链路结构.md#ardy)。

`OutputSegmentCoordinator` 和 Adapter Feature Runtime 使用 `MaterialMotionComposer` 读取 Adapter 当前 Profile、`motion_material_catalog.v1` 和已登记动作曲线，并调用 `MotionPlanService` 生成最终参数计划。仅计划和必要的素材身份元数据进入桌面协议。

## Adapter 编译职责

1. 验证 schema、模型、profile revision、轴名、具体数值和执行形态。
2. 对合法的 `value_range` 内语义值进行标准化，并按 profile 映射为模型值。
3. 应用语义轴关系图，生成派生值和模型约束后的结果。
4. 根据音频或显式时长编排 pose、sequence、gaze、face、speech cues 和收势时间。
5. 生成参数轨道、激活时间、keyframe、语音调制和响应策略。
6. 将诊断、摘要和来源保留给 Motion Lab 与运行日志。

上述语义编译只在 Adapter 执行。动作资源仍由桌面 ModelEngine 预检；参数计划按 schema 与当前模型/Profile 身份复核。模型未就绪、资源不存在、计划无效或前一运行无法结算时，候选会被拒绝，不能改变当前运行的状态。

## 运行与参数融合

ModelEngine 在 Timeline 已建立段时钟后开始动作。Live2D runtime 的 `ActiveParameterMixer` 以 Cubism 当前基值为基础融合 Direct Plan、Cubism motion resource 帧、思考随动、语音随动和合法运行贡献；`ParameterPresentation` 对结果应用响应策略。混合器按参数保存上一帧的来源、呈现值和速度，来源切换从当前呈现状态开始衔接。前景动作只接管重叠参数，口型保持最高优先级，不通过启动动作时清空其他贡献来完成切换。

计划自然结束时，Direct Plan 的所有权按既有收束规则回到当前 Cubism 基值。这个过程不冻结环境动作，也不依赖额外 timeout。

## 模型加载与生命周期

Adapter 的编译结果带有当前模型和 Profile 身份，桌面在执行前复核身份与参数计划。桌面端模型 URL 变化由 renderer 管理请求代次和串行加载。新 URL 的初始化会先释放旧的 Live2D Delegate、模型 manager、Cubism Framework 和 GL manager，再创建新的 SDK 运行实例并加载模型。`LAppLive2DManager.changeScene()` 仅表示已初始化 SDK 实例内部替换模型，不能代表桌面端 URL 切换的完整生命周期。

`LAppAdapter` 能取得 `LAppModel` 对象，不表示模型资源已完成加载。Direct Plan 只有在模型进入 `CompleteSetup` 且播放时钟 reader 有效时才可启动。Profile-only 更新不触发 URL 切换，已经启动的正式计划继续使用创建时绑定的参数，直到计划结束或模型实例释放。更详细的失效规则和现场验证项见[三层运行架构收口计划](19-TypeScript运行时性能与架构优化计划/03-三层运行架构收口计划.md)。

## 本地交互动作

思考摇摆和 speech-only 动作也通过 ModelEngine 形成受控贡献。正式回复动作通过参数优先级接管重叠通道，思考摇摆在 Turn 终态或中断时进入释放，不能替代语义动作或建立独立的播放器。

素材组合动作沿用 Adapter 编译、桌面准入和混合释放路径。`AmbientMotionScheduler` 在 Adapter 内负责空闲来源选择和冷却，`AmbientActionDirector` 收口环境候选的实时准入和渐出释放，`ActiveParameterMixer` 负责环境计划与对话表现的参数级融合。

## 不变量

- Adapter 是动作输入、音频特征和参数计划的生产边界。
- PlaybackTimeline 是时钟边界；ModelEngine 不拥有音频或段完成协议。
- ModelEngine 只校验和执行已编译计划；连续动作 handoff 使用桌面最近实际在播的计划。
- Live2D runtime 是逐帧表现边界；它不反向解释 `motion_steps`。
- Cubism Framework / Core 只处理最后写入后的模型、Physics 和绘制。
- 编译失败必须可见，不能被修复成默认动作。

动作输入细节见[动作语义与参数编译](04-动作语义与参数编译.md)，播放边界见[播放同步编排设计](../01-架构与结构/04-播放同步编排设计.md)。
