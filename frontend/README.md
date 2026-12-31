# AG99live Frontend

Electron + Vue 桌面客户端负责模型展示、用户交互、播放编排和 Live2D 执行。它连接本机或局域网的 Adapter，接收完整回复段（`output.segment.v8`）或 OLV 增量输出（`olv.incremental_output.v2`），按段协调音频、字幕、动作与口型。完整段可选携带 ARDY 身体轨迹；实验对话模式在该段音频时间轴上同步采样。

## 边界

```text
AdapterConnection
  -> TurnPlaybackSessionStore
  -> TurnPlaybackOrchestrator
  -> PlaybackTimelineRuntime
  -> ModelEngine
  -> AG99 Live2D runtime
  -> transparent canvas / Spout2
```

- `adapter-connection/` 负责连接、协议解析和入站分发。
- `turn-playback/` 保存段事实、顺序和播放投影。
- `playback-timeline/` 负责时钟、sink 生命周期与终态。
- `model-engine/` 校验参数计划、模型身份与可播资源，衔接前后动作。语义编译、素材组合、动作预算和音频特征提取由 Python Adapter 完成。
- `live2d/`、`live2d-renderer/` 负责模型加载、参数融合、口型、Physics 和绘制。
- `spout/` 与 `electron/main/spout-sender.ts` 发布透明 Live2D 画布给 `AG99live.Live2D` Sender。
- `motion-lab/`、`action-lab/`、`views/` 和 `desktop-bridge/` 提供动作调校、窗口和桌面能力；动作实验室仅保留在 Web 控制面板。

SessionStore 不播放媒体，Timeline 不解释动作语义，ModelEngine 不创建第二个时钟，Live2D runtime 不读取 Turn 业务状态。迟到动作有独立的 1.8 秒尾部窗口；超过窗口的动作进入失败结算，不重播已经完成的音频。

### 单独预览身体动作

Web 动作实验室发起请求，Adapter 交付 `system.body_motion_preview`。`usePetDesktopRuntime.ts` 检查桌面是否空闲，`model-engine/bodyMotionTrack.ts` 核对 Profile 和参数许可，`runtimePort → LAppAdapter → LAppModel` 将轨迹交给 `ActiveParameterRuntime`。它用本地单调时钟插值，按 `body_motion` 来源参与现有混合器；独立预览没有音频、Turn 或段回执。

桌面只连接 Adapter，不填 ARDY 地址。回执表示接纳，不能确认实际位移。联调时同时更新 Web 控制页和 Electron，见[预览操作](../docs/部署与运行.md#ardy)。

### ARDY 对话模式

Adapter 可按每个 Persona 回复段并行准备 TTS、面部步骤和 ARDY 身体轨迹。所有材料结算并通过桌面预检后，才一起起播；身体轨迹跟随本段音频时钟。设置默认仍为 `legacy`，新模式不支持 OLV 或无音频段，且尚待用户实机验收。详见 [ARDY 1B 集成与验收](../docs/02-设计文档/26-ARDY分段同步起播/00-并行开发与集成.md)。

## 开发

```powershell
cd frontend
pnpm install --frozen-lockfile
pnpm run dev
```

开发服务器默认使用 `http://127.0.0.1:5173`；Adapter WebSocket 已允许该来源以及等价的 `http://localhost:5173`。如果修改 Vite 端口或通过其他 HTTP 来源打开开发页面，需要同步调整 Adapter 的 Origin 白名单。

| 命令 | 用途 |
| --- | --- |
| `pnpm run typecheck` | 检查 renderer、WebSDK 和 Electron main-process 类型。 |
| `pnpm run build` | 类型检查后构建桌面端。 |
| `pnpm run build:web` | 检查并构建 Web renderer。 |
| `pnpm run build:astrbot-page` | 从 `src/web-control/` 等源码构建插件控制页到 `../astrbot_plugin_ag99live_adapter/views/control-panel/`。部署时带上入口 HTML 及其引用的资源。 |
| `pnpm run build:spout-sender` | 使用 MSVC x64 重建 Windows Spout2 Sender。 |
| `pnpm run package:win` | 重建 Spout、构建 Electron 并生成 Windows x64 安装包。 |
| `pnpm run package:win:dir` | 重建并生成未压缩的 Windows x64 可运行目录，用于安装包前验收。 |

Spout Sender 需要 Visual Studio Build Tools，并将输出放入 `resources/spout/`。渲染进程只在 Live2D 画布完成真实绘制后读取帧，保留预乘 Alpha；OBS 应使用预乘 Alpha 合成模式。

Windows 安装包构建：

```powershell
cd frontend
pnpm install --frozen-lockfile
pnpm run package:win
```

安装包输出到 `frontend/release/`。该流程会将 Electron runtime、生产依赖、`uiohook-napi` 原生模块、Live2D Core 公共资源以及 Spout Sender 和 DLL 一起纳入安装包。构建 Spout Sender 需要安装带 MSVC x64 工具链的 Visual Studio Build Tools。

也可以直接双击仓库根目录的 `build-installer.cmd`，自动完成依赖安装、Spout 编译和 Windows 安装包构建。`runtime-core/` 是独立的原生运行时，不会被纳入本安装包。

## 验证范围

类型检查和编译测试覆盖协议与实现边界。真实播放需要在 AG99、TTS、Electron、真实 Live2D 模型和 OBS 中确认音频起播、口型、参数收势、快速中断、窗口切换和透明输出。

深入设计见[文档中心](../docs/README.md)。

## 许可

AG99live 前端自有代码按 MITNC-1.0 许可，见 [LICENSE](LICENSE)。Live2D Cubism、Spout 和其他第三方组件仍遵循各自的许可条款。
