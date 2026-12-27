# A · 一次动作规划与面部表情

先读[共享约定](00-并行开发与集成.md)和[25 号 Prompt](../25-ARDY中文对话动作规划与Prompt草案.md#prompt)。目标是让现有独立动作请求在新模式下给出身体提示词和表情，不新增翻译或纠错请求。

**可写**：`adapter/middleware/interaction_motion/ardy_expression.py`（新增）、`adapter/motion/compiler/` 中面部编译所需文件。只在专用入口启用分区限制，旧编译调用结果保持不变。**只读**：`independent.py`、`motion/provider_contract.py`、`motion/text_stream.py`、Profile、B 和 C 的文件。不要从主入口挂载。

## 交付与步骤

1. 提供 `plan_ardy_expression(...)`：由主线程传入已解析的当前 Provider、最终台词和意图、用户消息、对话与人格上下文、Profile、强度设置、身体能力和请求预算。参照 [独立动作请求](../../../astrbot_plugin_ag99live_adapter/middleware/interaction_motion/independent.py) 的消息结构，不直接调用会启动影子任务或数组解码的整条生成函数。
2. 复用轴描述和强度规则。只暴露该 Profile 合法面部轴；头身、口型开合、物理和调试轴不进入列表。能力缺失时只跳过对应分支。使用一次流式请求，先解析完整顶层对象，不用旧数组前缀解码器，不写旧训练样本。
3. 返回 `body_prompt`、`face_steps`、`body_error`、`face_error`，无错误用空字符串。身体复用 `normalize_ardy_prompt`，另查单行英文和能力约束，不把格式合法当成语义正确。面部非空时复用 `expression_record` 及轴值校验；仅有 ms 的停留步合法，但不能把整组停留当有效表情。缺字段或类型错误单独报告，另一侧合法仍可用。整个对象损坏时两侧都报告失败，取消继续传播。
4. 提供 `compile_ardy_face(...)`：仅处理有效非空步骤。复用 [MotionPlanService](../../../astrbot_plugin_ag99live_adapter/motion/compiler/service.py) 与真实段时长，隔离视线派生头部、头部派生躯干等关系。检查最终参数 ID，避免通过说话姿态重新写入身体或音频口型参数。返回现有 `MotionCompileResult`，不在这里发送消息。

## 独立检查

用 25 号手工样例检查方向、主体和否定。再对照“只往左瞥一眼”：允许视线、身体为 null，最终参数不能出现头部。确认仅表情错误时仍能交出合法英文，反向同理。用 uv / Python 3.12 做修改文件的静态检查即可。交回入口签名、输出样例、参数归属及需要主线程提供的信息；真实模型输出质量由用户验收。
