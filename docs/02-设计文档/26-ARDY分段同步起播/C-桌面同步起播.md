# C · 桌面按段备齐、同步起播

先读[共享约定](00-并行开发与集成.md)和[播放同步编排设计](../../01-架构与结构/04-播放同步编排设计.md)。目标是首版普通带音频段使用已有 Timeline 一次起播；Web 手动预览继续用本机单调时钟。

**可写**：仅 `frontend/src/` 下的 `turn-playback/`、`playback-timeline/`、`types/bodyMotionTrack.ts`、`model-engine/bodyMotionTrack.ts`、`app/playbackTimelineWiring.ts`、必要的 Live2D 播放端口与参数运行时。**不改**：入站协议解析、生成文件、控制页、构建产物、Python、C++。主线程负责入站和组合根接线。

## 交付与步骤

1. 对已解析的新模式段提供准备入口，明确告知主线程调用方法。复用 `BodyMotionTrack` 与 [轨迹校验](../../../frontend/src/model-engine/bodyMotionTrack.ts)，提取公共校验，不伪造预览过期时间。核对段身份、Profile 版本与哈希、参数绑定、帧数、数值范围。身体与表情各自区分准备中、就绪、无需、失败；材料未到不能判为无需。
2. 在 [段调度](../../../frontend/src/turn-playback/useTurnPlaybackOrchestrator.ts) 释放文字和音频前检查全部必需材料及资源。[旧选择器](../../../frontend/src/turn-playback/selectors.ts) 接受 `motion.pending`，不能直接用它判断新模式已齐备，也不能全局改掉旧模式。等待事件唤醒，不加轮询。防止重复通知二次启动。
3. 一次交给 [PlaybackTimelineRuntime](../../../frontend/src/playback-timeline/playbackTimelineRuntime.ts)。准备阶段可绑定读取器，不等首音回调才允许启动音频，否则会相互等待。首音触发字幕与轨道共用零点。对话身体由同段音频时钟取样，不能使用预览的 `performance.now()`、合成尾段或服务帧起点。20 FPS、40 帧，音频暂停则保持。
4. 身体占用期间按最终参数 ID 排除说话随动或素材的重叠写入；保留口型与非冲突参数。短音频结束即释放，不为身体延长段；长音频不循环首窗。打断、换模型、断连、段替换要清理待播和在播贡献。旧回调不得清除新段，结束后不追帧、不补播。

## 独立检查

从现有手动预览轨迹结构准备一份与目标 Profile 匹配的输入，不提交模型数据。按语音先到、动作先到两种顺序走查，缺项时不能释放字幕、音频或动作。重复就绪只起播一次，等待中打断应为零次。另查明确无需身体、失败结算与暂停。运行 `frontend` 的 `pnpm run typecheck`，交回准备入口、资源释放路径和仍需实机确认的现象。
