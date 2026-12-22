# C++ 发行版 Live2D 渲染核心重新审查与设计方案

> 状态：已完成静态预览纵向切片并通过 Release 编译；真实画面验收待完成
> 日期：2026-12-22  
> 适用范围：AG99live C++ 发行版的 Live2D 渲染窗口和渲染核心  
> 当前行为基线：TypeScript/Electron + Python Adapter

本文重新审查仓库中保留的 C++ Live2D/D3D11 实现，并为后续发行版建立新的渲染边界。本文不把现有 `runtime-core`、旧 Native 协议或当前 `NativeModel` 视为可以直接继承的产品架构。

## 当前进度（2026-12-22）

- 已新增 `ag99-live2d-static-preview`，从本地 Mk6 的 `model3.json` 加载 MOC3、纹理和 Cubism shader。它复用 D3D11 Composition Surface 与 Cubism renderer，当前仍是静态模型预览，不代表完整动态渲染架构已经完成。
- 已新增独立 `ProjectionPolicy`，按 TS 当前规则组合视口、模型矩阵和用户缩放/偏移，并覆盖宽画布模型放入竖向窗口时的宽度归一化。可选的 `model3.json` Layout 也由预览加载；Mk6 当前没有 Layout 字段，因此其默认模型矩阵不变。
- 静态预览现在使用可调整大小、可被系统识别的应用窗口。窗口变化会重建 Composition swap-chain buffers、更新 Cubism render-target size 并重绘；Resize 失败会关闭预览并报告 HRESULT。已加入 `WM_DPICHANGED` 建议窗口矩形处理，但进程 DPI awareness 和跨屏验证仍未完成。C++ 预览目前使用默认缩放 `1.0` 和零偏移，尚未接入设置存储或 Render IPC。
- 预览在同步加载 Mk6 模型和两张 8192 纹理前显示窗口，并将启动阶段日志写入独立的 `logs/ag99-live2d-preview.log`，避免与正式宿主日志混写。
- 已在 Windows x64 Release 下完整编译该目标。当前构建目录为 `render-core/build-r5`，可执行文件位于 `render-core/build-r5/Release/ag99-live2d-static-preview.exe`。
- 本机 Cubism Native SDK、DirectXTK、`nlohmann/json` 和构建产物都位于 `render-core/_deps/` 或 `render-core/build-r5/`，由 `.gitignore` 排除，不进入源码提交。
- SDK 包为 Cubism Native `5-r.5`。原始压缩包 SHA-256 为 `7FF3A4BBC19C0A8728965AA522AB77EB11B252916453E68A8A78D3B71188BB12`；SDK 自带 `cubism-info.yml` 记录 Core、Framework 和 Samples 的版本哈希。Cubism D3D11 样例脚本指定 DirectXTK `dec2023`。
- Alpha 静态审查修正了原先的缺陷判断：TS 和 Native 使用不同的输入纹理预乘路径，但当前源码表明两边都会生成预乘的合成输出；还需要画面验收才能判断模型边缘和遮罩结果是否一致。
- 尚未完成窗口可视验收。因此不能据此确认模型位置和缩放、预乘 Alpha、遮罩边缘或 DPI 行为正确。当前预览仅在显示和尺寸变化时绘制，不用于帧率或性能判断。
- 已确认预览进程可创建 HWND，系统窗口枚举能读取标题；此前未发现窗口是因为旧窗口使用 tool window 扩展样式。当前截图捕获没有得到可用于确认模型像素内容的可靠画面，因此首帧、模型位置、遮罩和 Alpha 仍待人工验收。
- 下一步记录 Mk6 与 TS 的静态画面对比；根据真实差异修正投影或 Alpha，然后实现并验证 Per-monitor DPI 和持续帧调度。不把本次编译通过当作产品验收。

## 1. 结论

C++ 发行版可以开始设计，但应从“重新建立渲染核心”开始，而不是继续扩展当前旧 Native Runtime。

当前产品链路已经明确：

```text
AstrBot / AG99
        ↓
Python Adapter
  对话接入、功能调度、动作计划、音频特征、模型/Profile资料
        ↓
桌面运行时
  TypeScript：持续开发和行为验证
  C++：稳定发行实现
        ↓
Live2D 模型、音频、窗口和本地交互
```

C++ 发行版的行为来源是当前 TS/Electron 和 Adapter。C++ 不反向约束 TS 开发，也不需要兼容仓库中已经废弃的旧 C++ 协议。

第一阶段只做 C++ Live2D 渲染窗口。这个窗口应当是纯渲染组件，不负责：

- AstrBot 或 Adapter 连接；
- 对话、Persona、Future Feature 或主动策略；
- 动作语义编译和素材组合；
- 音频分析；
- 截图、麦克风和桌面感知；
- Web 控制页业务；
- `control.playback_finished` 等后端业务终态。

它只接收已经整理好的本地渲染命令，维护模型状态，执行每帧参数更新和绘制。

## 2. 外部技术评估

### 2.1 保留 D3D11 + DirectComposition

当前 Windows 桌宠场景仍适合使用 D3D11 + DirectComposition：

- Cubism Native 官方样例仍提供 D3D11 实现；
- 当前项目需要透明、无边框、置顶和可拖拽的桌面窗口；
- DirectComposition 可以承接 D3D11 交换链并由系统合成透明窗口；
- 现有 `D3D11CompositionSurface` 已经完成了设备、Composition target、visual 和 swap chain 的基本接线。

因此，第一阶段不切换到 D3D12、OpenGL 或 WebView 渲染。切换图形 API 不会解决当前真正的问题，反而会增加 Cubism 集成、透明窗口和资源生命周期的验证面。

Windows Visual layer / Windows.UI.Composition 可以作为未来输入窗口和设置窗口的 UI 技术候选，但不作为 Live2D 模型绘制核心。它不能替代 Cubism 的模型更新、参数混合和模型绘制。

### 2.2 不把“更现代的 API”当作目标

发行版的目标是稳定的模型渲染、低占用和可维护的边界。应优先解决：

1. Alpha 管线一致性；
2. Cubism 模型更新顺序；
3. 帧率和时钟；
4. GPU 设备丢失；
5. DPI 和窗口缩放；
6. 纹理、模型和渲染资源的生命周期；
7. 可诊断性和真实设备验收。

只有在这些问题解决后，才有意义比较 D3D11、Windows Composition 或其他窗口技术的实际性能。

### 2.3 固定 Cubism Native SDK 的版本和资源来源

当前 `render-core/CMakeLists.txt` 要求使用 `CubismSdkForNative-5-r.5`，但配置时只检查若干头文件、DirectXTK 目录和 shader 文件是否存在，不会验证 SDK 内容。当前本机使用包的 SHA-256 和 SDK 自带的 Core、Framework、Samples 哈希已在上面的进度记录；这些哈希尚未成为构建时的强制校验。

这对新发行版尤其危险。Cubism Native R5 已经改变了 motion calculation order、shader 初始化和部分 D3D11 资源管理方式；R5 beta2 还引入了多设备支持。发行版必须把 Native Framework、Native Samples、Core 二进制和 shader 作为同一组可复现依赖固定下来，至少在仓库中记录：

- SDK 名称和版本：`Cubism 5 SDK for Native R5`；
- Framework tag 和 commit；
- Samples tag 和 commit；
- Core 头文件、库文件和 shader 的校验值；
- 构建时实际使用的 SDK 版本和 GPU 渲染能力。

新渲染核心不得因为“本机 SDK 能编译”就默认接受任意 R5 beta 或更早版本。先固定 SDK，再实现设备恢复和更新调度，才能判断问题来自 AG99 代码还是 SDK 差异。

本次技术复核使用的资料：

- [CubismNativeFramework 5-r.5](https://github.com/Live2D/CubismNativeFramework/releases/tag/5-r.5)
- [CubismNativeSamples 5-r.5](https://github.com/Live2D/CubismNativeSamples/releases/tag/5-r.5)
- [IDXGIFactory2::CreateSwapChainForComposition](https://learn.microsoft.com/en-us/windows/win32/api/dxgi1_2/nf-dxgi1_2-idxgifactory2-createswapchainforcomposition)
- [ID3D11Device::GetDeviceRemovedReason](https://learn.microsoft.com/en-us/windows/win32/api/d3d11/nf-d3d11-id3d11device-getdeviceremovedreason)
- [WM_DPICHANGED](https://learn.microsoft.com/en-us/windows/win32/hidpi/wm-dpichanged)

## 3. 当前 C++ 渲染实现的审查结果

以下是基于当前源码的静态审查结果。严重等级是针对未来发行版的阻塞程度，不等同于当前 TS 产品的线上故障等级。

### 3.1 P2：TS 与 Native 使用不同 Alpha 输入路径，视觉等价待验收

两端的配置不同，但仅凭配置不同不能判定最终合成格式不一致：

- C++ WIC 纹理加载路径没有执行显式预乘，Cubism renderer 设置 `IsPremultipliedAlpha(false)`。
- Cubism Native R5 的 `Framework/src/Rendering/D3D11/Shaders/CubismEffect.fx` 中 `PixelNormal` 会执行 `color.xyz *= color.w`；`CubismRenderState_D3D11.cpp` 的 Normal blend 使用 `ONE` 和 `INV_SRC_ALPHA`。因此该路径仍会产出预乘的帧缓冲颜色。
- TS 上传 PNG 时使用 `UNPACK_PREMULTIPLY_ALPHA_WEBGL`，Cubism renderer 设置 premultiplied alpha，WebGL context 也启用预乘 Alpha。
- C++ composition swap chain 声明 `DXGI_ALPHA_MODE_PREMULTIPLIED`。

所以现有静态代码没有证明 C++ 交换链收到的是 straight-alpha 输出；先前将其定为 P1 管线缺陷的判断不成立。当前真正未确认的是两种纹理输入路径在 Mk6 的半透明边缘、遮罩以及 Multiply/Screen drawable 上能否得到与 TS 一致的可见结果。

发行版应明确区分纹理输入 Alpha 模式和最终 Surface 输出 Alpha 模式，并根据实际模型资源选择 Cubism shader 路径。完成 Mk6 在透明、黑色和浅色背景上的截图对比之前，不更改 `IsPremultipliedAlpha(false)`，也不把 Alpha 作为已证实的运行时故障。

### 3.2 P1：当前 C++ 没有 GPU 设备丢失恢复

当前 `Present`、`ResizeBuffers` 和 `BeginFrame` 失败后，主循环直接退出。代码中没有：

- `GetDeviceRemovedReason()`；
- D3D11 device removed/reset 分类；
- 设备资源重建；
- Cubism renderer 重新绑定；
- 模型纹理重新上传；
- Composition visual 重新接管；
- 设备丢失后的运行时状态恢复。

这对于发行版不可接受。桌面窗口可能因为驱动重置、显示器热插拔、休眠唤醒、远程桌面切换或 GPU 驱动异常失去设备。

新设计应把设备相关资源集中到 `RenderDevice`，并把模型 CPU 资源和 GPU 资源分开：

```text
ModelAsset / CPU model data
        ↓
RenderDevice rebuild
        ↓
Cubism GPU renderer + textures + composition surface
```

设备重建期间，渲染窗口可以暂停绘制，但不能丢失当前模型、Profile、动作计划和播放时钟。

### 3.3 P1：`NativeModel` 不是渲染组件

当前 `render-core/src/native_model.cpp` 约 2500 行，内部同时持有：

- Cubism 模型和资源；
- Physics、Pose、EyeBlink、Breath；
- 旧动作资源和 Idle motion；
- 旧 `motion_intent` 编译器；
- `parameter_plan` 解析；
- 参数混合器；
- 预动作、环境动作和思考随动；
- 光标凝视；
- 音频和口型；
- 桌面设置；
- 回执终态；
- Turn 相关状态。

这使得它无法成为“纯渲染窗口”的基础。后续不应继续在这个类中添加功能，也不应把它整体搬进发行版。

目标是把当前类拆成以下边界：

```text
CubismModelAsset
  模型文件、纹理、Physics、Pose、Expression、参数元数据

ParameterRuntime
  读取本地渲染计划，收集贡献，混合并写入参数

CubismModelInstance
  Cubism 参数、模型更新、效果更新和资源生命周期

Live2dRenderer
  Cubism D3D11 renderer、mask、纹理绑定和 Draw

RenderSurface
  D3D11 device、swap chain、DirectComposition、Present

RenderWindow
  HWND、窗口输入、DPI、显示/隐藏和窗口尺寸
```

这些模块不能接收 Adapter JSON，也不能自行发送对话或播放回执。

### 3.4 P1：当前 C++ 帧循环与 TS 的活动帧率策略不一致

当前 C++ 主循环持续执行：

```text
UpdateCursorGaze
BeginFrame
UpdateAndDraw
Present(1, 0)
Sleep(1)
```

即使模型隐藏、窗口在后台或没有任何活动，也会持续运行绘制路径。

当前 TS 已经具备活动帧率策略：

- 前台目标帧率：60；
- 后台目标帧率：10；
- 使用累积 deadline，避免高刷新屏幕下的定时漂移；
- 根据文档可扩展到输出消费者和窗口可见性。

C++ 发行版应实现独立的 `FrameScheduler`：

```text
Active      60 FPS
Background  10 FPS
Hidden      1-5 FPS 或暂停
Resizing    临时提高频率，结束后恢复
DeviceLost  不绘制，只等待恢复
```

动作、Physics、Blink、Breath 和口型必须使用实际的单调时钟差值，不应通过“固定每帧 1/60 秒”推进。

### 3.5 P1：Spout 回读会阻塞渲染线程

当前启用 Spout 时，每帧在渲染主线程中执行：

```text
GetBuffer
CopyResource
Map(D3D11_MAP_READ)
逐行复制 RGBA
```

`Map` 会等待 GPU 完成复制，可能让渲染线程被 GPU/CPU 同步点阻塞。Spout 不应成为 Live2D 基础渲染路径的一部分。

新设计应把 Spout 作为独立输出消费者：

- 默认关闭时不创建 readback 资源；
- 开启时使用固定大小的 staging ring；
- 渲染线程只提交复制命令；
- 后台线程读取已经完成的旧帧；
- 队列满时丢弃旧输出帧，不阻塞模型绘制；
- Spout 失败不能让模型窗口退出。

### 3.6 P1：旧 C++ 的模型更新顺序不能直接作为发行版实现

现有 C++ 大致执行：

```text
UpdateMotion
更新音频信号
ApplyParameterFrame
Physics / Pose
CubismModel::Update
Draw
```

当前 TS 运行时还包含：

- 前一帧参数状态的保存和恢复；
- Cubism motion resource 与参数计划的分离；
- Expression 贡献收集；
- Drag、Gaze、Breath、Blink 和 LipSync 的优先级混合；
- Physics 前的唯一参数写入；
- Physics 后的 Pose；
- 参数提交和异常处理；
- 模型更新后的时序诊断。

因此新 C++ 不能以“两个函数调用顺序看起来相同”为等价依据。官方 Cubism Native Samples 的 5-r.5 更新记录已经说明，Cubism 的 motion calculation order 改为由 `CubismUpdateScheduler` 统一处理。发行版应优先使用当前 SDK 提供的更新调度能力；只有当前 SDK 接口无法覆盖 AG99 的参数混合边界时，才在其外层增加自己的 `ParameterRuntime` 阶段，不应继续复制旧样例中的手工调用顺序。

在此基础上，AG99 的帧阶段应明确为：

```text
1. 读取单调时钟，计算 bounded delta
2. 读取本地 RenderCommandQueue
3. 恢复上一次提交的 Cubism 参数基线
4. 更新 Cubism motion / expression 资源
5. 采样 Adapter 生成的音频特征和播放时钟
6. 收集 parameter plan、lip-sync、gaze、drag、breath、blink 等贡献
7. 进行一次 ParameterRuntime 混合并写入
8. 执行 Physics
9. 执行 Pose
10. 提交参数并记录回读诊断
11. 调用 CubismModel::Update
12. 绘制并 Present
```

该顺序应以 TS 当前实现为参考，通过少量可观测黄金帧样本验证，而不是逐函数翻译旧 C++。

### 3.7 P2：模型渲染兼容提示没有统一来源

TS 当前对部分模型使用了特殊渲染设置，例如 DeepSeek 模型启用高精度遮罩和更大的 clipping mask buffer。C++ 没有对应的统一模型渲染提示入口。

发行版不应在代码中继续写：

```text
if model path contains "DeepSeek"
```

应将模型相关渲染兼容性写入模型本地的 `render_profile` 或 Adapter 下发的模型资料中，例如：

```json
{
  "mask_precision": "high",
  "clipping_mask_buffer_size": 1024,
  "premultiplied_alpha": true,
  "canvas_policy": "portrait"
}
```

这类资料描述模型如何渲染，不描述模型如何对话，也不属于动作协议。

### 3.8 P2：DPI 和窗口尺寸仍是像素级实现

当前窗口处理了 `WM_SIZE`，但没有独立处理 `WM_DPICHANGED`。窗口位置使用屏幕像素和固定边距，模型矩阵也直接使用窗口像素尺寸。

发行版需要明确区分：

- logical size；
- physical framebuffer size；
- device pixel ratio；
- Cubism model canvas size；
- Composition swap chain size。

窗口移动到不同 DPI 的显示器时，应重新计算 framebuffer 和投影矩阵，不能只等待下一次 `WM_SIZE`。

### 3.9 P2：设备选择和诊断能力不足

当前使用默认硬件适配器创建 D3D11 device，没有：

- GPU 名称、显存和 feature level 日志；
- 显式的高性能适配器选择；
- WARP 降级策略；
- debug layer 仅开发版启用；
- 每帧 CPU/GPU 时间和 Present 状态诊断。

发行版至少需要把设备信息写入启动日志，并保留可关闭的性能诊断开关。开发版可以启用 D3D11 debug layer，发行版默认关闭。

### 3.10 P1：投影对齐已实现首轮修正，视觉验收待完成

旧的 `D3D11Renderer::Draw()` 只根据窗口宽高做缩放，然后乘上 `CubismModelMatrix`；`Resize()` 也只记录新宽高。它没有对应 TS 的逻辑屏幕边界、用户缩放/偏移约束以及宽画布模型在竖向窗口中的归一化处理。

TS 端由 `LAppView::initialize()` 根据 canvas 宽高计算逻辑屏幕矩形，设置视图缩放并约束平移；`LAppLive2DManager::onUpdate()` 负责宽画布模型的竖窗修正和投影矩阵组合。TS 还会在模型加载时应用可选的 `model3.json` Layout。

当前 C++ `ProjectionPolicy` 已按同一套规则生成 MVP，并在模型加载时应用可选 Layout。设置存储和 Render IPC 尚未接入，因此 C++ 预览使用默认缩放 `1.0`、零偏移。视图矩阵使用 framebuffer 的宽高比；Per-monitor DPI 感知和 logical-to-physical 窗口尺寸仍归 `RenderWindow`，尚未实现。

仍需通过 Mk6 的竖向/横向窗口和 TS 画面对比检查模型位置、缩放及裁剪范围。源码对应只能证明采用了相同规则，不能证明最终像素结果一致。

### 3.11 P1：Cubism D3D11 设备资源仍是全局静态所有权

当前 `D3D11Renderer::ConfigureDevice()` 调用全局的 `CubismRenderer_D3D11::SetConstantSettings()`，`ReleaseDeviceResources()` 则调用全局的 `CubismDeviceInfo_D3D11::ReleaseAllDeviceInfo()`。这适合单设备、单模型的旧宿主，但不适合发行版需要的设备重建和未来多窗口场景：

- 设备重建时无法从一个明确的 `RenderDevice` 实例知道哪些 Cubism 资源属于旧设备；
- 一个渲染窗口的释放可能影响同一进程中的其他 Cubism renderer；
- 设备丢失恢复没有明确的“销毁旧设备资源 → 创建新设备 → 重新绑定模型纹理和 renderer”的事务边界；
- 测试无法只替换一个设备对象验证恢复路径。

Cubism Native R5 已经把部分渲染器资源从单例方向改为设备信息对象，并加入多设备支持。新实现应把 Cubism device info 的创建、绑定和释放收进 `RenderDevice`，禁止新的渲染模块直接调用全局 `ReleaseAllDeviceInfo()`。如果当前 R5 API 仍然要求全局入口，也要在 `RenderDevice` 内封装唯一调用点，并为单设备发行版明确生命周期不变量。

### 3.12 P1：旧 Native 仍自行选择动作并轮询输入，越过纯渲染边界

当前 `NativeModel` 在没有活动动作时会从 `Idle` 组随机选择并启动 motion；同时 `UpdateCursorGaze()` 在渲染循环中轮询光标位置、维护 dwell 状态并创建 gaze 交互状态。它还直接处理设置、预动作、环境动作、Turn 关联和终态回执。

这些功能不是“把参数写入 Cubism 模型”所必需的能力，而是旧 Native Runtime 的业务编排。继续保留它们会形成第二套动作调度器和第二套输入状态机，最终导致 TS/Adapter 和 C++ 的行为再次分叉。

新渲染核心只应接收已经决定好的本地渲染输入：

- `parameter_plan` 或已编译的参数轨迹；
- `expression`、`blink`、`breath`、`physics` 等模型效果的明确输入；
- 光标或拖拽经过 Render IPC 传入的归一化目标；
- 播放时钟和音频特征；
- 模型视口与渲染设置。

C++ 可以保留窗口级鼠标采样，因为窗口必须处理拖拽和命中；但采样结果只能成为局部 `RenderCommand`，不能在渲染核心里自行决定动作、发起对话或维护 Turn。

### 3.13 P2：正式宿主的尺寸变化、Present 失败和设备丢失仍没有统一状态机

旧正式宿主的 `WM_SIZE` 回调直接调用 `ResizeBuffers()`，失败后只返回；`BeginFrame()` 或 `Present()` 失败也没有统一恢复流程。新的静态预览已单独处理 Resize 失败并关闭预览，但它还没有覆盖设备丢失恢复。当前问题仍包括：

1. 窗口正在调整尺寸，当前帧暂时不能提交；
2. 交换链需要重建，但设备仍然有效；
3. D3D11 设备已经被移除或重置，所有旧 GPU 资源都不能继续使用。

发行版应由 `RenderDeviceState` 统一表示 `Ready`、`Resizing`、`DeviceLost`、`Recovering`、`Failed`，由 `RenderSurface` 把 HRESULT 分类后交给恢复协调器。调整尺寸不应销毁模型 CPU 资源，设备丢失也不能直接让主进程退出；只有恢复失败超过明确重试策略时，才报告不可恢复错误。

### 3.14 P2：Spout 回读入口放在 Surface，导致输出消费者污染基础接口

`D3D11CompositionSurface` 目前公开了 `ReadbackRgba()`。这使任何调用方都可以在渲染线程触发同步 GPU readback，也让 Surface 同时承担窗口显示和外部帧输出两个职责。

新的基础 Surface 只应提供呈现和尺寸管理。Spout、调试截图或未来其他输出都应实现 `RenderOutputConsumer`，由渲染核心在提交帧后异步分发一个 GPU 资源或 staging slot。输出消费者可以丢帧、暂停或失败，但不能改变模型更新、Present 和设备恢复的主路径。

## 4. 发行版渲染核心目标架构

建议保留仓库中的 `render-core/` 名称，但重新定义它的边界。`render-core` 不再代表完整 Native Runtime，而代表可复用的 C++ Live2D 渲染核心。

目标结构：

```text
render-core/
  include/ag99/render/
    render_device.hpp
    render_surface.hpp
    render_window.hpp
    frame_scheduler.hpp
    projection_policy.hpp
    model_asset.hpp
    cubism_model_instance.hpp
    parameter_runtime.hpp
    live2d_renderer.hpp
    render_commands.hpp
    render_diagnostics.hpp
    render_output_consumer.hpp
  src/render/
    render_device.cpp
    render_surface.cpp
    render_window.cpp
    frame_scheduler.cpp
    projection_policy.cpp
    model_asset.cpp
    cubism_model_instance.cpp
    parameter_runtime.cpp
    live2d_renderer.cpp
    render_diagnostics.cpp
    render_output_consumer.cpp
  src/app/
    render_host_main.cpp
```

第一阶段的 `render_host_main` 只做：

1. 初始化 Win32 窗口；
2. 初始化 D3D11 和 DirectComposition；
3. 初始化 Cubism Framework；
4. 加载模型；
5. 读取本地 Render IPC；
6. 驱动帧循环；
7. 销毁资源。

它不包含 `runtime-core`，不直接连接 Adapter，也不引用旧 `NativeRuntimeCoordinator`。

## 5. 运行时所有权

### 5.1 过渡阶段

过渡阶段由 TS Desktop Runtime 继续拥有唯一的 Adapter WebSocket 和播放时钟：

```text
Python Adapter
      ↓ WebSocket
TS Desktop Runtime
      ↓ Render IPC
C++ Live2D Render Window
```

TS 向 C++ 发送的不是完整后端事件，而是本地渲染命令：

- `load_model`
- `model_sync`
- `parameter_plan`
- `ambient_parameter_plan`
- `pre_action_parameter_plan`
- `audio_feature_track`
- `playback_started`
- `playback_position`
- `playback_stopped`
- `reset`
- `settings_patch`
- `shutdown`

C++ 只返回：

- `renderer_ready`
- `model_loaded`
- `render_error`
- `device_lost`
- `device_recovered`
- `performance_sample`

C++ 渲染窗口不发送对话输入，也不负责后端 Turn 终态。

### 5.2 最终发行版

当输入窗口、音频播放和本地设备能力也迁移到 C++ 后，最终结构可以变成：

```text
C++ Desktop Runtime
  ├─ AdapterTransport
  ├─ PlaybackRuntime
  ├─ InputRuntime
  ├─ SettingsBridge
  └─ RenderWindow
```

其中 `RenderWindow` 仍然保持纯渲染边界。它可以位于同一进程，也可以继续作为独立进程；这由性能和崩溃隔离需求决定，不影响渲染接口。

## 6. 协议边界

C++ 发行版使用当前 TS/Adapter 协议作为上游契约，但渲染核心不直接理解后端协议。

分层如下：

```text
Adapter WebSocket Protocol
  output.segment.v7
  engine.parameter_plan.v3
  ag99.audio_features.v1
  model_sync
        ↓
Desktop Runtime Adapter
        ↓
Render IPC Contract
        ↓
Live2D Render Core
```

这样可以同时满足两个要求：

- C++ 发行版使用最新稳定协议；
- Live2D 渲染核心不被 Adapter、AstrBot 或 Future Feature 的业务字段污染。

旧 C++ `runtime-core` 的 JSON parser、旧 session assembler、旧动作编译器和旧业务回执不进入新渲染核心。

## 7. 参数和模型更新边界

`ParameterRuntime` 是发行版中唯一允许批量写入 Cubism 参数的模块。每帧固定为：

```text
收集贡献
  → 按 parameter index 分组
  → 应用 source priority 和 operation
  → 进行范围裁剪
  → 一次写入
  → 回读校验
```

参数计划来自 Adapter。C++ 不重新实现语义动作编译，不读取动作素材，不解析 Persona 文本。

模型资源由 `ModelAsset` 管理：

- `model3.json`
- `.moc3`
- PNG 纹理
- `physics3.json`
- `pose3.json`
- expression 资源
- model-local render profile

资源加载与帧执行分开。模型切换必须在渲染线程完成，旧模型的 Cubism renderer、纹理和 effects 全部释放后才加载新模型。

## 8. 第一阶段实现顺序

### Phase 0：建立渲染基线

- 固定当前 Mk6 模型、Cubism Native SDK R5 的 tag/commit/hash 和 shader 资源；
- 记录 TS 的透明边缘、遮罩、模型矩阵和帧率行为；
- 记录 TS 的 logical viewport、physical framebuffer、DPI、缩放和偏移；
- 建立 `parameter_plan.v3` 的最小渲染输入样本；
- 建立普通空闲、口型、眼睛、头部、Physics 和打断后的可见样本；
- 明确 Alpha、DPI、帧率和设备丢失验收标准。

状态：SDK 和本地模型资源已固定；TS/C++ 黄金截图和运行时样本仍待采集。

### Phase 1：重建纯渲染宿主

- 从现有 `d3d11_composition_surface.*` 和 `d3d11_renderer.*` 提取可复用底层；
- 新建 `RenderDevice`、`RenderSurface`、`RenderWindow`；
- 新建 `ProjectionPolicy`，让模型矩阵和 framebuffer 尺寸使用同一套输入；
- 明确纹理输入 Alpha 模式与 Surface 输出 Alpha 模式，并通过 Mk6 截图验证 TS/Native 等价性后再统一具体路径；
- 删除渲染核心对旧 `NativeModel`、`runtime-core` 和 Adapter 的依赖；
- 先实现本地模型加载和静态绘制；
- 加入窗口隐藏、恢复、Resize 和 DPI 处理。

状态：独立投影策略、Mk6 静态加载、可调整大小预览、Resize 重绘及独立启动日志已实现并通过 Release 编译；Alpha/DPI 视觉验收及正式宿主拆分仍未完成。

### Phase 2：完成设备生命周期和渲染诊断

- 把 Cubism D3D11 设备资源收进 `RenderDevice`；
- 实现 `Ready`、`Resizing`、`DeviceLost`、`Recovering`、`Failed` 状态转换；
- 在设备被移除前记录 `GetDeviceRemovedReason()`；
- 重建 D3D11、DirectComposition、Cubism renderer、纹理和 render target；
- 记录 GPU 名称、feature level、帧耗时、Present 结果和恢复次数；
- 通过窗口缩放、显示器切换、休眠唤醒和强制 TDR 验证恢复路径。

### Phase 3：接入模型效果和参数执行

- 实现模型加载、Physics、Pose、Expression、Blink 和 Breath；
- 实现 `ParameterRuntime`；
- 仅接收 Adapter 已生成的 `parameter_plan.v3`；
- 让口型使用 Adapter 音频特征和播放时间采样；
- 记录每帧参数贡献、口型状态和模型更新耗时。

### Phase 4：接入 TS 到 C++ 的 Render IPC

- TS 继续连接 Adapter；
- TS 继续拥有真实音频播放时钟；
- C++ 接收模型、计划、特征和播放状态；
- 完成 Mk6 普通 TTS、OLV、动作、口型和打断验收；
- 不让 C++ 直接连接 Adapter。

### Phase 5：迁移本地播放和输入

- 将音频设备和播放时钟迁移到 C++；
- 将文本输入窗口迁移到 C++；
- 按设备权限决定是否迁移麦克风和截图；
- 保持设置页面继续使用 Adapter Web 控制页；
- 只有在当前功能稳定后才删除 TS 对应的发行版路径。

### Phase 6：发行版封装

- 固定 Cubism Native SDK 和 DirectX 依赖；
- 打包 shader、运行时 DLL、模型资源和默认配置；
- 生成设备、模型、协议和渲染能力诊断日志；
- 只发布最新协议路径；
- 不提供旧 C++ 协议兼容开关。

## 9. 复用和废弃清单

### 可以作为底层候选复用

- `render-core/src/d3d11_composition_surface.cpp`
- `render-core/src/d3d11_renderer.cpp`
- Cubism Framework 初始化和文件回调
- D3D11 device/context 的基本创建代码
- 模型纹理绑定和 Composition visual 的基础实现

### 不应整体复用

- `render-core/src/native_model.cpp`
- `render-core/src/main.cpp`
- `runtime-core/`
- `native_runtime_coordinator`
- `native_transport`
- `motion_compiler`
- `motion_scheduler`
- 旧的音频终态和 OLV 业务编排
- 旧的桌面观察、Presence、Bilibili 和设置查询聚合逻辑

### 需要单独审查后再决定

- `audio_runtime`
- `speech_signal`
- `native_host`
- `spout_output`
- 旧的模型资源加载辅助函数

这些模块不能因为“已经是 C++”就自动进入发行版。

## 10. 发行版验收

### 渲染正确性

- Mk6 模型透明背景无黑边、白边和半透明污染；
- 头发、眼睫毛、遮罩和加法/乘法 drawable 表现正确；
- 模型切换后旧纹理和旧参数不会残留；
- Resize、DPI 切换和多显示器移动后比例正确；
- 隐藏/显示不会丢失模型状态。

### 表演正确性

- 普通 TTS 的音频、口型和动作时间轴一致；
- OLV 首音、首特征和首口型顺序正确；
- 动作计划不会覆盖口型；
- Physics、Pose、Blink、Breath 和参数计划的优先级稳定；
- 打断、重连和模型切换后活动参数全部释放。

### 资源和稳定性

- 无 Adapter 时渲染窗口仍能启动并显示本地模型；
- 设备丢失后能够恢复，不需要重启整个桌面运行时；
- Spout 关闭时不产生 GPU readback；
- Spout 开启时不能阻塞主渲染帧；
- 前台、后台、隐藏状态的 CPU/GPU 占用分别记录；
- 真实 Windows 设备上记录 D3D11 feature level、GPU、显存和帧耗时。

## 11. 当前决定

本设计采用以下决定：

1. C++ 发行版重新设计，不继续扩展旧 C++ Native Runtime。
2. 第一阶段只重建纯 Live2D 渲染核心。
3. 第一阶段保留 D3D11 + DirectComposition。
4. C++ 不直接连接 Adapter，过渡阶段通过本地 Render IPC 接入 TS。
5. 参数计划、音频特征和动作语义继续由 Python Adapter 生成。
6. C++ 只负责本地模型、参数执行、效果更新、窗口和绘制。
7. `ProjectionPolicy`、设备生命周期和渲染输出消费者是发行版的基础边界，不能继续由 `NativeModel` 或 `D3D11CompositionSurface` 隐式承担。
8. 静态投影策略已按 TS 的投影分支修正并完成首轮实现；先用 Mk6 画面对比验证投影和 Alpha，再完成 DPI、帧调度、设备恢复和 readback，之后再讨论图形 API 替换。
9. 旧 C++ 协议、旧动作编译器、旧 Idle 选择器和旧业务模块不作为发行版基础。

