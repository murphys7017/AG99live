<div align="center">

# AG99live

### 点燃自己的历史

**她有自己的神态与表达方式，不会机械地说出答案，而是自然地回应你。**

一个专注于 AI 角色实时表现的 Live2D 桌宠项目。

[观看实机演示](https://www.bilibili.com/video/BV1tMk9zRECU) · [部署与运行](docs/部署与运行.md) · [GitHub](https://github.com/murphys7017/AG99live)

![AG99live 项目封面](docs/assets/readme/readme-cover.jpg)

</div>

## 看她如何回应

[![AG99live Live2D 角色实机动态展示](docs/assets/readme/ag99live-demo.gif)](https://www.bilibili.com/video/BV1tMk9zRECU)

**点击画面，观看完整实机演示。**

回复从屏幕中的角色口中说出。字幕、声音、口型、表情和动作属于同一次交流。她不是等对话结束后再播放一段装饰动画，而是在回复进行时持续呈现。

## 让动作来自这次对话

大多数 AI 桌宠已经能接入语言模型、语音和 Live2D。AG99live 把精力放在更难被一张功能清单说明的地方：**角色的动作是否真的在回应眼前这句话。**

### 动作不是关键词触发的贴纸

回复语义可以转化为结构化动作意图，再结合当前 Live2D 模型的 Profile 编译为可执行表现。动作由角色能力约束，经过校验、限幅和连续性处理后进入播放，不是把模型输出直接写进 Live2D 参数。

### 一句话不是一个动作点

长回复可以分段到达。AG99live 按回复段关联语音和动作，让角色随着说话逐步表现；前一段尚未结束的姿态，也能自然交接给下一段。

### 声音、神态与动作走同一条时间线

字幕、音频、口型、语义动作、Cubism Physics 和待机表现由桌面播放与参数混合链路协同。新输入到来时，当前播放可以被打断和收口，迟到的动作不会重新播放已经结束的声音。

### 为 Live2D 角色本身设计

不同模型的参数与可动范围并不相同。AG99live 使用模型扫描和 Profile 描述角色能力，再把通用动作意图映射到具体模型。项目还公开了专门面向 Live2D 表现训练的[动作生成模型](https://huggingface.co/AkiPolaris777/ag99live-live2d-expression-model)。

## 这份体验如何构成

```text
AG99 / AstrBot
对话、人设、模型与插件
        ↓
AG99live Adapter
消息、语音、动作与模型资源接入
        ↓
AG99live Desktop
播放编排、参数混合与 Live2D 呈现
```

AG99live 不另造一套聊天和记忆系统。后端负责理解与生成，Adapter 负责连接，桌面运行时专注于把角色表现做好。配套后端 AG99 基于 AstrBot 扩展，围绕桌面角色的实时交互持续演进。

在 Web 控制台的「动作实验室」中，还可以用一句英文描述[单独预览 ARDY 身体动作](docs/部署与运行.md#ardy)。独立服务生成骨骼动作，Adapter 根据模型 Profile 映射到头部和躯干。当前正在用 Mk6 验证效果；日常聊天沿用原有动作与表情，运行桌宠无需安装 ARDY。

## 继续探索

- [完整实机演示](https://www.bilibili.com/video/BV1tMk9zRECU)
- [AG99 配套后端](https://github.com/murphys7017/AG99)
- [AstrBot 上游项目](https://github.com/AstrBotDevs/AstrBot)
- [Stream Host 直播扩展](https://github.com/murphys7017/astrbot_plugin_ag99live_stream_host)
- [Desktop Awareness 桌面感知扩展](https://github.com/murphys7017/astrbot_plugin_ag99_desktop_awareness)
- [NeuroBrain 情绪模型扩展](https://github.com/murphys7017/astrbot_plugin_neurobrain)
- [架构与开发文档](docs/README.md)

## 名称与许可

**AG99** 的名称灵感来自 SCP 基金会中文分部作品《SCP-CN-1559 — 青鸟》中的 AG-99 相关设定。“点燃自己的历史”表达的是项目愿景：希望虚拟伙伴能通过一次次交流，留下独属于彼此的经历。项目与作品作者及 SCP 基金会没有官方关联。

AG99live 自有软件代码和文档按 [MITNC-1.0](LICENSE) 许可；该许可不向 Anthropic, PBC 及其关联方授予使用权。

仓库中的 Live2D 模型、贴图、动作、预览素材和第三方 SDK 可能适用不同许可，不受项目许可证替代。使用或再分发前，请检查各自的授权文件。
