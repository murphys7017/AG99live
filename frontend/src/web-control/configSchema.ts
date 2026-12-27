/**
 * Shapes served by the plugin's `control/config/schema` endpoint.
 *
 * The control page must not declare the plugin configuration itself: the
 * backend spec is the single source of truth for fields, bounds, defaults and
 * descriptions, so a new setting only has to be declared once on the server.
 */

export type ConfigFieldKind = "text" | "secret" | "json" | "int" | "float" | "bool" | "model" | "provider" | "choice";

export type ConfigField = {
  key: string;
  kind: ConfigFieldKind;
  label: string;
  description: string;
  default: string | number | boolean;
  minimum?: number;
  maximum?: number;
  step?: number;
  maxLength?: number;
  required: boolean;
  optionsFrom?: "providers" | "models" | "sttProviders";
  visibleWhen?: { key: string; value: string };
  multiline?: boolean;
  options?: Array<{ value: string; label: string }>;
};

export type ConfigSection = {
  key: string;
  label: string;
  description: string;
  fields: ConfigField[];
};

export type ConfigValues = Record<string, Record<string, string | number | boolean>>;

export type ProviderOption = {
  id: string;
  model: string;
  type: string;
};

export type ConfigSchemaResponse = {
  sections: ConfigSection[];
  defaults: ConfigValues;
  providers: ProviderOption[];
  sttProviders: ProviderOption[];
};

export type SettingsSaveResponse = {
  ok: boolean;
  settings?: ConfigValues;
  error?: {
    code: string;
    field?: string;
    detail?: string;
  };
};

/** Human-readable copy for the codes the backend can reject a patch with. */
export const CONFIG_ERROR_FALLBACKS: Record<string, string> = {
  settings_patch_must_be_non_empty_object: "没有需要保存的修改。",
  settings_patch_invalid: "提交的修改无法解析。",
  settings_fields_invalid: "存在无法识别的配置分组。",
  settings_field_unsupported: "存在无法识别的配置项。",
  settings_value_invalid: "取值格式不正确。",
  settings_value_required: "这一项不能为空。",
  settings_value_too_long: "内容超出长度上限。",
  settings_value_out_of_range: "取值超出允许范围。",
  settings_provider_unknown: "所选 Provider 在 AstrBot 中已不存在，请重新选择。",
  performance_curve_provider_required: "启用表演曲线后必须选择一个 Provider。",
  independent_motion_provider_required: "启用独立动作生成后必须选择一个 Provider。",
  ardy_service_url_required: "使用 ARDY 对话或预览时，请填写运行 ARDY 的主机服务地址。",
  ardy_independent_required: "请先启用独立动作生成并选择动作生成 Provider。",
  ardy_service_url_invalid: "ARDY 服务地址必须是有效的 ws:// 或 wss:// WebSocket 地址。",
  expression_intensity_thresholds_invalid: "情绪等级分数上限必须按中性、一级、二级依次递增，且二级上限低于 10。",
  passive_behavior_provider_required: "启用后台被动动作后必须选择一个 Provider。",
  weather_api_host_invalid: "请输入和风天气控制台提供的专属 API Host。",
  weather_auth_method_invalid: "天气认证方式无效。",
  weather_coordinate_invalid: "经纬度无效，请填写范围内且最多两位小数的坐标。",
  weather_refresh_interval_invalid: "天气刷新间隔须为 10 到 30 分钟。",
  weather_day_night_requires_weather: "启用昼夜环境前，请先启用天气与环境状态。",
  weather_refresh_too_soon: "手动刷新间隔至少为 60 秒。",
  weather_refresh_blocked: "天气请求已暂停，请先修正凭据或等待限流冷却结束。",
  plugin_config_persistence_unavailable: "当前无法写入插件配置，请在 AstrBot 中检查插件状态。",
  settings_save_failed: "保存失败，配置已回滚到修改前的状态。",
};

export function isFieldVisible(
  field: ConfigField,
  values: ConfigValues[string] | undefined,
): boolean {
  const rule = field.visibleWhen;
  return !rule || values?.[rule.key] === rule.value;
}

export function writeField(
  values: ConfigValues,
  path: string,
  next: string | number | boolean,
): void {
  const [section, key] = path.split(".");
  if (!section || !key) return;
  const bucket = values[section] ?? (values[section] = {});
  bucket[key] = next;
}
