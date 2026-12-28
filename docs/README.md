# AG99live 文档中心

AG99 是以桌面体验为中心的智能体主应用；AG99live 是连接智能体后端与桌面角色的身体运行时。AG99/AstrBot 侧负责对话、Provider、人设、记忆与插件策略；AG99live Adapter 负责消息和本地能力接入，Electron 桌面端负责渲染、播放与用户交互。AstrBot 是 AG99 的上游框架与兼容生态来源。

本文档集描述当前源码和运行边界；主文不堆叠被替代方案与逐批日志，历史变更通过 Git 查阅。文档索引最近复核：**2026 年 12 月 27 日**。专项计划和状态页的进度可能不同步；涉及当前实现或运行验收时，以源码和页面中可追溯的验收证据为准。跨计划的未完成实现、待实机验收和候选方向统一汇总在[当前状态与验收边界](01-架构与结构/06-当前状态与验收边界.md)。

## 当前工作：验证 Mk6 身体动作

| 要解决的问题 | 入口 |
| --- | --- |
| 常规对话、陪伴、媒体反馈和动作分别到了哪一步？ | [项目状态与优先级](01-架构与结构/06-当前状态与验收边界.md#now) |
| 如何单独试一次 ARDY？ | [跨机部署与首轮预览](部署与运行.md#ardy) → [验收记录与故障定位](02-设计文档/24-ARDY身体动作生成双链路接入计划.md#next) |
| 两条连接分别传什么？为什么页面提示成功但仍需看画面？ | [部署图](04-流程图与分析图/02-部署与进程边界图.mmd) · [预览协议](01-架构与结构/02-WebSocket协议契约.md#ardy) |
| 验收后先改哪里？ | [按结果决定下一步](02-设计文档/24-ARDY身体动作生成双链路接入计划.md#decision) · [对话接入顺序](02-设计文档/24-ARDY身体动作生成双链路接入计划.md#implementation) |
| ARDY 对话如何分给 2–3 个子 agent？ | [三份独立任务、接口与主线程集成清单](02-设计文档/26-ARDY分段同步起播/00-并行开发与集成.md) |

手动预览和实验性的 ARDY 对话模式都已进入源码；对话模式仍以 `legacy` 为默认，完整跨机播放等待用户实机验收。ARDY 的 Windows 推理服务是独立程序，与仓库中停用的 C++ 桌宠客户端无关。

## 当前代码基线

当前源码中的统一产品版本号为 **AG99live 1.0.0**。这个版本号用于标识代码版本，不代表当前计划与运行验收已经全部完成，也不代表版本冻结已经确认。源码中可直接确认的版本组合如下：

| 组成 | 代码来源 | 当前版本 |
| --- | --- | --- |
| AG99live 产品 | 根目录 `VERSION` | `1.0.0` |
| Desktop 前端 | `package.json`、`frontend/package.json` | `1.0.0` |
| AG99live Adapter | `astrbot_plugin_ag99live_adapter/metadata.yaml` | `1.0.0` |
| Runtime Core | `runtime-core/CMakeLists.txt` 读取根目录 `VERSION` | `1.0.0` |
| Render Core | `render-core/CMakeLists.txt` 读取根目录 `VERSION` | `1.0.0` |
| WebSocket 协议封套 | `astrbot_plugin_ag99live_adapter/protocol/schema_manifest.json` | `v2` |
| 完整输出段 | Schema manifest | `output.segment.v8` |
| 动作意图 | Schema manifest | `engine.motion_intent.v4` |
| 参数计划 | Schema manifest | `engine.parameter_plan.v3` |
| 桌面身体预览轨迹 | Schema manifest | `engine.body_motion_track.v1` |
| 可选 ARDY 服务 / 骨骼窗口 | `motion/ardy/service_client.py` 与外部服务 | `ag99.ardy_motion_service.v2` / `ardy.motion_chunk.v1` |
| 动作模型基线 | Hugging Face 模型标签 | `v7-20261102` |

当前动作素材生产路径已迁入 Python Adapter：Adapter 维护 `motion_material_catalog.v1`、读取动作曲线、组合素材并编译参数计划，也负责环境动作候选和冷却。TypeScript 桌面端负责 Profile/身份校验、准入、执行与参数混合。Mk6 等真实模型与真实 Provider 的专项运行验收仍待完成，状态见[第 18 号动作计划](02-设计文档/18-动作素材组合与三层动作体系计划/README.md)。

TypeScript/Electron 与 Python Adapter 是当前唯一的持续开发基线，功能行为以这条链路为准。仓库中的 C++ Native Runtime 属于旧版实现，其协议和运行时行为不约束 TS/Adapter 开发；当前工作不维护 C++ 兼容分支，也不以 TS/C++ 一致性作为验收门槛。未来若重建 C++ 发布实现，应在 TS/Adapter 契约稳定后独立开展，并逐项审查可复用的 Cubism/D3D11 底层。

## 从这里开始

如果第一次接触仓库，先读根目录 [README](../README.md)，再按下面的路径进入对应深度：

1. **了解项目和运行它**：根目录 README、[部署与运行](部署与运行.md)、[Frontend README](../frontend/README.md)、[Adapter README](../astrbot_plugin_ag99live_adapter/README.md)。
2. **理解当前实现**：[项目总览](01-架构与结构/01-项目总览与模块职责.md)、[当前状态与验收边界](01-架构与结构/06-当前状态与验收边界.md)、[当前实现与交互表现基线](01-架构与结构/10-当前实现与交互表现基线.md)。
3. **追踪一条回复如何播放**：[动作链路](01-架构与结构/03-前后端动作链路结构.md)、[播放同步](01-架构与结构/04-播放同步编排设计.md)、[端到端时序](01-架构与结构/05-端到端消息播放时序.md)。
4. **修改动作和播放机制**：[ModelEngine](02-设计文档/01-ModelEngine边界与分层设计.md)、[角色表演编排](02-设计文档/02-角色表演系统与编排.md)、[动作语义与参数编译](02-设计文档/04-动作语义与参数编译.md)。
5. **研究实验或历史决策**：阅读设计文档中的专项计划；审计快照和讨论稿只用于了解背景，不作为当前实现规范。

| 需要回答的问题 | 文档 |
| --- | --- |
| AI 应如何依据模型实际数据编写 Profile 和动作生成 Prompt | [AI 动作生成与 Profile 编写指南](../.ai/action-generation-guide.md) |
| 项目由哪些模块组成，目录如何分工 | [项目总览与模块职责](01-架构与结构/01-项目总览与模块职责.md) |
| 前后端传什么，当前协议版本是什么 | [WebSocket 协议契约](01-架构与结构/02-WebSocket协议契约.md) |
| 输入、AG99、Adapter 和前端如何连成一条链路 | [前后端动作链路结构](01-架构与结构/03-前后端动作链路结构.md) |
| 音频、字幕、动作和口型如何共享时钟 | [播放同步编排设计](01-架构与结构/04-播放同步编排设计.md) |
| 想看端到端时序、失败和终态 | [端到端消息播放时序](01-架构与结构/05-端到端消息播放时序.md) |
| 哪些内容已进入源码，哪些还需要真实运行确认 | [当前状态与验收边界](01-架构与结构/06-当前状态与验收边界.md) |
| 当前动作表现链路、资源边界和优化优先级 | [当前实现与交互表现基线](01-架构与结构/10-当前实现与交互表现基线.md) |
| 动作由哪条路径生成，Persona 分段如何绑定动作与 TTS | [动作生成与 Persona 分段关联](01-架构与结构/07-动作生成与Persona分段关联.md) |
| 已公开的动作生成模型、基础模型和版本标签 | [Hugging Face 动作生成模型](https://huggingface.co/AkiPolaris777/ag99live-live2d-expression-model) |
| 实机演示视频 | [Bilibili 实机演示](https://www.bilibili.com/video/BV1tMk9zRECU) |
| Persona 动作生命周期重构与当前事实归属 | [统一重构计划](01-架构与结构/08-Persona动作生命周期统一重构计划.md)、[动作生成与 Persona 分段关联](01-架构与结构/07-动作生成与Persona分段关联.md) |
| 连续存在感、注意力表现层目标与实施阶段 | [连续存在感与注意力表现层方案](01-架构与结构/09-连续存在感与注意力表现层方案.md) |
| ModelEngine 的职责和执行边界 | [ModelEngine 边界与分层设计](02-设计文档/01-ModelEngine边界与分层设计.md) |
| 2D/Cubism 与 3D 模型运行时切换的范围与阶段 | [2D 与 3D 模型运行时切换计划](02-设计文档/20-2D与3D模型运行时切换计划.md) |
| ARDY 身体动作与现有动作链路并存、分阶段接入及 Profile 重定向 | [ARDY 身体动作生成双链路接入计划](02-设计文档/24-ARDY身体动作生成双链路接入计划.md) |
| 表演编排、语音线索和说话随动 | [角色表演系统与编排](02-设计文档/02-角色表演系统与编排.md) |
| OLV 全生命周期流式的实施阶段、依赖与验收 | [OLV 全生命周期流式实施计划](02-设计文档/12-OLV全生命周期流式实施计划.md) |
| OLV 增量事件、音频信用、动作期限与终态 | [OLV 增量输出事件与生命周期契约](02-设计文档/13-OLV增量输出事件与生命周期契约.md) |
| 轻量预动作的上下文、ASR 触发、参数接管与验收 | [轻量预动作 Prompt 与接入说明](02-设计文档/14-轻量预动作Prompt与接入.md) |
| 桌面大范围变化观察的算法、优先级与撤销 | [桌面变化观察计划](desktop-observation-plan.md) |
| AG99 插件负责的返回电脑检测、准入与现场验收 | [返回电脑互动计划](desktop-return-plan.md) |
| `turn_id`、`message_id`、`sequence` 与播放身份 | [协议身份与顺序](02-设计文档/03-协议身份与顺序.md) |
| 动作语义、稀疏序列、参数计划和关系图 | [动作语义与参数编译](02-设计文档/04-动作语义与参数编译.md) |
| N.E.K.O 功能方向和优先级 | [N.E.K.O 功能学习与 AG99live 边界扩展](02-设计文档/06-N.E.K.O功能学习与AG99live边界扩展.md) |
| 后续新增、优化与重新组织的总清单 | [功能扩展与体验改进汇总](02-设计文档/10-功能扩展与体验改进汇总.md) |
| 动作素材扫描、重组和三层动作来源计划 | [动作素材组合与三层动作体系计划](02-设计文档/18-动作素材组合与三层动作体系计划/README.md) |
| TypeScript 运行时依赖、调用链审阅与定向优化计划 | [TypeScript 运行时性能与架构优化计划](02-设计文档/19-TypeScript运行时性能与架构优化计划/README.md) |
| AG99 与 AG99live 的产品定位和职责关系 | [产品定位与项目职责](02-设计文档/11-产品定位与项目职责.md) |
| 已有能力的可用性、入口和拟人化问题 | [已有能力可用性与拟人化审计](02-设计文档/09-已有能力可用性与拟人化审计.md) |
| 参考项目与能力契约 | [参考项目与能力契约](02-设计文档/08-参考项目与能力契约.md) |
| AG99live 与 AG99 的边界和实施路线 | [AG99live 与 AG99 联合边界与扩展路线](02-设计文档/07-AG99live与AG99联合边界与扩展路线.md) |
| Adapter、Interaction Orchestrator 与 Provider 重构计划 | [Adapter、Interaction Orchestrator 与 Provider 重构计划](02-设计文档/15-Adapter-Orchestrator-Provider重构计划.md) |
| AG99live 插件当前架构差距、宿主兼容审阅和分阶段优化路线 | [AG99live 插件架构审阅与优化路线](02-设计文档/21-AG99live插件架构审阅与优化路线.md) |
| 陪伴功能的状态、判断、主动消息与共读 | [Feature Runtime 架构](02-设计文档/22-Adapter桌面陪伴功能运行时架构.md) |
| 媒体事件与最近触发结果如何验收 | [媒体反馈与触发结果](02-设计文档/23-媒体反馈与陪伴触发结果可见性计划.md) |
| 旧版 C++ Native Runtime 的历史结构记录（已取代，不是当前实施计划） | [C++ Native Runtime 整体架构重设计](02-设计文档/16-C++原生运行时整体架构重设计.md) |
| C++ 发行版 Live2D 渲染核心重新审查与设计方案 | [C++ 发行版 Live2D 渲染核心重新审查与设计方案](superpowers/specs/2026-12-22-cpp-release-renderer-review-and-design.md) |
| TypeScript 运行时的端口、身份、终态和连接就绪边界 | [TypeScript 运行时架构收口](02-设计文档/17-TypeScript运行时架构收口.md) |
| AG99 桌面主应用与身体接入计划 | AG99 仓库 `docs/Yakumo/dev/desktop-application-and-body-integration-plan.md` |
| 千问表情数据导出与 VTS 候选筛选 | [当前导出入口](../experiments/README.md) |
| 小模型和 VTube Studio 原始数据的边界 | [小模型训练](05-小模型训练/01-动作小模型训练前置条件与职责边界.md) |
| Persona 输出、M0/M1/M2 与动作意图训练样本如何归一化 | [Persona 动作意图样本归一化契约](05-小模型训练/04-Persona动作意图样本归一化契约.md) |
| 需要可视化查看模块、时序或状态机 | [架构图集](04-流程图与分析图/README.md) |

## 文档权威

| 事实 | 唯一来源 | 文档应做什么 |
| --- | --- | --- |
| 协议版本 | `astrbot_plugin_ag99live_adapter/protocol/schema_manifest.json` | 以 manifest 和生成类型为准；协议文档只解释 Schema 职责和使用边界。 |
| 产品版本 | 根目录 `VERSION` | `scripts/sync_version.py` 同步 Desktop 和 Adapter，CMake 直接读取，`scripts/check_version_consistency.py` 校验。 |
| 桌面运行配置 | Adapter 插件配置中的 `desktop_runtime_settings` | Web 页面写入 canonical snapshot；TS 与 Native 连接时应用同一份值。 |
| 前端协议类型 | `frontend/src/types/protocol.ts` 与生成文件 | 描述解析和使用边界。 |
| Adapter 生命周期 | `astrbot_plugin_ag99live_adapter/` | 描述 AG99 输入、段聚合、服务和清理。 |
| 前端播放和动作执行 | `frontend/src/` | 描述组合根、所有权与终态。 |
| 第三方 Cubism 行为 | `frontend/src/live2d/WebSDK/Framework/` 与 `Core/` | 只引用其公开职责；不修改随附上游文档。 |
| VTube Studio 能力 | 官方 API 与 `vts-data-recorder/` 实现 | 记录本项目实际读取和保存的事实。 |

## 文档状态

文档标题和正文开头会说明页面属于哪一种状态：

- **当前实现**：描述源码已经存在的职责、接口和行为，发现冲突时优先修正文档或回到源码核对。
- **设计/计划**：描述仍在推进、实验或等待其他仓库配套的方案，不能当作已交付能力。
- **验收边界**：记录静态检查无法证明、需要 AG99、TTS、Electron、真实模型或设备确认的事项。

根目录 README 只负责项目入口和快速理解；详细配置集中在 Adapter/Frontend README；架构和动作表现以本目录的当前实现文档为准。新增功能时先决定它属于当前实现还是设计计划，再补到对应的单一事实来源。

## 维护规则

1. 修改协议 Schema 时，先更新 manifest 和生成类型，再同步 [协议契约](01-架构与结构/02-WebSocket协议契约.md)。
2. 修改所有权、时钟或终态时，同步播放设计和端到端时序；不要另建“修复记录”文档。
3. 修改动作输入、编译或 profile 时，同步动作语义、ModelEngine 和动作生成/Persona 分段关联文档。
4. 将真实运行才能确认的结论写入[当前状态与验收边界](01-架构与结构/06-当前状态与验收边界.md)，避免用静态检查代替运行证据。
5. `README.md`、`frontend/README.md`、插件 README 和录制器 README 只保留各自读者需要的入口信息，并链接到这里的深入说明。
6. Mermaid 图源只作可视化补充；版本、边界和行为结论以本文档集链接的正文与源码为准。

## 目录

```text
docs/
├─ 01-架构与结构/       # 系统、协议、链路、播放和验收
├─ 02-设计文档/         # ModelEngine、表演编排、身份和动作编译
├─ 04-流程图与分析图/   # 当前架构、数据流、时序和状态机图源
└─ 05-小模型训练/       # 训练边界与 VTube Studio 原始录制
```
