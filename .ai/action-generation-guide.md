# AI 动作生成与 Profile 编写指南

本文供 AI 助手修改 AG99live 的模型 Profile 和动作生成 Prompt 时使用。目标是让模型参数语义有真实依据，让 Prompt 与运行时能力、输出协议保持一致。

## 权威来源

- `astrbot_plugin_ag99live_adapter/live2d/model_profiles/<model>.json` 是仓库内按模型维护的默认覆盖配置。`axis_overrides` 修改通用轴默认值，`extra_axes` 声明通用轴表没有覆盖的真实模型轴。
- `<model-directory>/ag99/semantic_axis_profile.json` 是具体模型目录内生成和编辑的运行时 Profile。由模型扫描和 Profile Editor 管理，不能代替仓库里的模型默认覆盖文件。
- `live2d/semantic_axis_profile.py` 定义通用轴、默认关系和 Profile 生成、校验逻辑。修改 `model_profiles` 前应确认生成器实际读取并应用了准备修改的字段。
- `live2d/scanner/scan.py` 负责从模型资源扫描参数、表情、动作和校准信息。`frontend/src/components/SemanticAxisProfileEditor.vue` 与 `frontend/src/data/profileEditorGuide.ts` 描述当前 Profile 编辑和校验界面。
- 动作生成 Prompt 分为通用 Persona 路径、独立动作 Provider 路径和训练模型路径。分别检查 `middleware/interaction_motion/prompt_builder.py`、`middleware/interaction_motion/independent.py`、`prompts/trained_expression.py`，共享情绪幅度规则位于 `prompts/expression_intensity.py`。

## 编写 Profile

### 先确认模型事实

1. 用 `*.model3.json` 和 `*.cdi3.json` 确认模型引用的资源、参数 ID、参数名称和分组。参数名称只能作为线索，语义仍需结合该参数实际驱动的部位确认。
2. 检查关联的 `.motion3.json` 和 `.exp3.json`，了解参数在哪些动作或表情中变化，以及它与其他参数的关系。
3. 使用 AG99live 的模型扫描结果和已加载模型的实际参数范围确定绑定。动作曲线中的观测值不能直接当作完整合法范围。
4. 在目标 Live2D 模型上预览 neutral、语义正负方向和强度变化。记录实际可见的表情或姿态变化，再确定 Profile 语义。
5. VTube Studio 数据只能作为行为线索。不得将其参数映射、取值范围或校准值直接复制为 AG99live Profile 数据。

无法从资源、扫描或运行时确认的参数含义和数值范围，应标记为待验证，不要补造一个看起来合理的值。

### 配置语义轴

- 先寻找通用轴中语义匹配的项目，只为当前模型补充必要的 `axis_overrides`。只有没有合适通用轴且模型存在独立可控参数时，才新增 `extra_axes`。
- `parameter_id` 必须来自当前模型实际可写的参数。一个模型参数只能绑定到一个语义轴。
- `neutral` 表示该模型自然放松或静止时的语义位置。正负语义准确描述轴值相对 neutral 增大或减小的表现。
- 语义轴采用 Profile 定义的数值范围，通常是 `0..100`。`parameter_bindings.output_range` 才是实际 Live2D 参数映射范围，两者不能混用。
- `invert` 用于翻转语义轴与参数的映射方向。先用目标模型预览确认方向，再设置该字段。
- 一侧动作或单向参数应如实表达可动方向。neutral 位于范围端点时，另一方向只能保持 neutral，不能描述成模型实际无法完成的动作。
- `soft_range`、`strong_range`、`extreme_range` 都必须位于 `value_range` 内，并按真实可见幅度设置。范围端点不等于每次表演都应使用的值。
- 若只调整默认值，应在该模型的 `axis_overrides` 中修改生成器支持的字段。不要把运行时 `semantic_axis_profile.json` 的完整结构直接复制进默认覆盖文件。

例如某轴 `neutral` 为 `100`，向负语义端点 `0` 的行程为 35%，其语义轴值应为 `65`。这个计算不代表绑定参数值也是 `65`，实际参数目标还要经过该轴的 binding 映射。

## 编写动作 Prompt

- 修改前先确认当前路径、输入字段、模型轴注入方式和解析器接受的输出形状。Prompt 不能自行扩展输出协议或生成不存在的轴。
- 动态能力列表是可用轴的唯一清单。根据各轴的 `description`、`neutral`、`negative_semantics`、`positive_semantics` 和 `usage_notes` 选择参数，不要按常见命名猜测 Profile 意义。
- 情绪级别分数上限和各级行程由 `prompts/expression_intensity.py` 提供默认值，并可在 AG99live 控制页的“系统设置 > 情绪表情强度”中调整。默认分界为 0 中性、1–5 一级、6–7 二级、8–10 三级；默认主要轴行程为 35%、65%、90%，配合轴为 25%、45%、65%。行程百分比不是轴值百分比。
- 情绪语义可以细微，画面幅度仍须可辨。平静语气、轻声表达或低分情绪不应被解释成贴近 `neutral` 的小偏移；有正向情绪分值时至少按一级最低行程执行，只有真正中性才保持 `neutral`。运行时编译器会落实这一最低行程：适配器附加等级元数据，编译器对最终进入参数计划的已选 primary/hint 面部轴保留下限，连续过渡仍由既有参数轨迹与参数混合器完成；模型生成的动作 JSON 不需要增加等级字段。
- 本地环境动作与素材组合按当前模型 Profile 的 `strong_range` 定幅，再由桌面端统一动作强度倍率调节。不要用固定原始参数值替代模型 Profile。
- 有明确情绪时优先组合至少两个互补的可用面部轴，并让同一表情阶段需要同时开始的轴出现在同一步。头部、身体、肩部和视线补充姿态、重心与舞台强调，不替代表情。
- 左右轻摆是可选表现，适合时加入，不适合时自然省略，不增加强制校验。
- 新动作接管时，参数混合器沿用当前已显示的参数值和速度；旧动作独占轴平缓回到中性。预动作取消、待机动作释放和正式动作切换都应保留这条连续性。
- 保持动作序列稀疏，只写本步新开始或确实改变的轴。遵循当前步数、时长、字段和单段调用契约。
- 不要在多个 Prompt 文件里重复维护相同规则。共用规则放在共享构建位置，再检查通用 Persona、独立 Provider 和训练模型路径确实都能获得该规则。
- 修改 Profile 中供 Prompt 使用的英文轴描述或备注时，检查 `prompts/expression_axes.py` 的转换规则是否需要同步。

## 验证

- 检查 JSON 语法、Profile schema、参数 binding 唯一性、范围约束、neutral 和正负语义。
- 用实际模型扫描或生成的 Profile 验证修改后的轴、参数 ID、输出范围和 neutral；模型 Profile 文件语法有效不等于绑定语义正确。
- 构建各 Prompt 路径的最终文本，确认动态轴信息、强度说明和输出协议无冲突，也没有重复注入过长的规则。
- 运行受影响的定向测试和静态检查。若无法运行目标模型，应明确列出需要模型预览确认的语义和幅度。
- Adapter 源码只修改 `astrbot_plugin_ag99live_adapter/`。部署副本由 `deploy_adapter.ps1` 同步，不作为源码编辑位置。
