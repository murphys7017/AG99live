# 千问桌宠表情数据

目标实验模型是 Qwen3.5 2B。训练目标是 `ag99live.timed_ms.v1`：从 Motion Lab 的 Provider 记录和 VTube Studio 录制中导出毫秒动作候选，供人工审核、回放筛选和后续微调使用。旧的 `duration_weight`、`axis_levels` 等动作形态会在数据准备阶段转换成 timed-ms；只有接受结果能可靠恢复时才进入候选集，其他记录进入 `quarantine.jsonl` 并保留原因与来源上下文。

在本目录运行以下 PowerShell 命令。可以单独指定 Motion Lab 数据库，也可以重复传入 `--vts-db`。每次导出读取各数据库的一致快照，在 `data/timed/` 下建立独立目录。新录制正常结束后，重跑同一命令即可包含新增的 take。

```powershell
$motionDb = 'D:\GitHub\AstrBot\data\plugin_data\astrbot_plugin_ag99live_adapter\state\motion_lab.sqlite3'
uv run --no-project --python 3.12 python .\export_timed_dataset.py --motion-db $motionDb --vts-db "$env:LOCALAPPDATA\AG99live\vts-data-recorder\recordings.sqlite3"
```

`candidates.jsonl` 每行是一段台词的 OpenAI messages，assistant 输出形如 `[{"ms":240,"gaze_x":54},{"ms":380}]`。这是当前唯一的模型目标形态；不得输出 `duration_weight`、`axis_values` 或 `motion_steps`。Motion Lab 的 `manifest.jsonl` 同时保留结构化原始目标和原始 `provider_text`，便于逐条复核转换；它还记录来源、源形态、转换状态和审核状态。`quarantine.jsonl` 保存无法可靠恢复的样本及具体原因；`report.json` 汇总 Provider、转换类别、恢复来源和隔离原因。所有记录默认待人工审核，不会自动生成训练/验证切分。

生成记录默认纳入所有 Provider；使用重复的 `--provider-id` 参数可以主动筛选。适配器接受结果是最终动作目标的依据；当旧原始形态缺少总时长时，可用接受结果中保存的 `duration_hint_ms` 补齐，并在 manifest 标记。VTube Studio 使用原始参数帧和转写时间计算目标毫秒数。可安全裁剪的轴映射越界样本会保留并标为 `mapping_warning`；帧覆盖不足、无法形成有效轨迹等情况会进入隔离清单。

默认匹配 VTS 模型 Mk6 和 Mk6_1.0 的语义轴配置。更换模型时同时指定 `--vts-model-name` 与 `--profile`。历史录制一直标记为 recording 时，可传 `--include-open-takes` 从当前快照取回有连续帧的片段，后续转写仍可能修订。

`assemble_timed_bundle.py` 可将本地历史聚合数据、Motion Lab 快照和 VTS 快照合并为一个 bundle，并分别生成 `direct/`、`converted/`、`historical-standardized/` 子集。最后一类是已符合 timed-ms 格式、但历史转换来源不完整的旧聚合数据。非目标 `profile_id` 的候选单独放入 `other-profiles/`，不会混入主训练集。bundle 中所有记录仍需人工审核。

历史 Spark 脚本、训练配置与本地产物见[旧实验归档](archive/spark-x26/README.md)。
