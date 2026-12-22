#include "ag99/live2d/projection_policy.hpp"

#include <Math/CubismMatrix44.hpp>
#include <Math/CubismViewMatrix.hpp>

#include <algorithm>
#include <cmath>

namespace ag99::live2d {
namespace {

using Live2D::Cubism::Framework::CubismMatrix44;
using Live2D::Cubism::Framework::CubismViewMatrix;

constexpr float kMinViewScale = 0.8f;
constexpr float kMaxViewScale = 2.0f;
constexpr float kMinViewOffset = -1.5f;
constexpr float kMaxViewOffset = 1.5f;

}  // namespace

bool ProjectionPolicy::BuildMvp(
    std::uint32_t width,
    std::uint32_t height,
    float model_canvas_width,
    const std::array<float, 16>& model_matrix_values,
    ProjectionSettings settings,
    std::array<float, 16>& output) noexcept {
  if (width == 0 || height == 0 || !std::isfinite(model_canvas_width)
      || model_canvas_width <= 0.0f || !std::isfinite(settings.scale)
      || !std::isfinite(settings.offset_x)
      || !std::isfinite(settings.offset_y)) {
    return false;
  }

  for (const float value : model_matrix_values) {
    if (!std::isfinite(value)) {
      return false;
    }
  }

  settings.scale = std::clamp(settings.scale, kMinViewScale, kMaxViewScale);
  settings.offset_x =
      std::clamp(settings.offset_x, kMinViewOffset, kMaxViewOffset);
  settings.offset_y =
      std::clamp(settings.offset_y, kMinViewOffset, kMaxViewOffset);

  const float ratio =
      static_cast<float>(width) / static_cast<float>(height);
  CubismViewMatrix view;
  if (ratio > 1.0f) {
    view.SetScreenRect(-ratio, ratio, -1.0f, 1.0f);
  } else {
    view.SetScreenRect(-1.0f, 1.0f, -1.0f / ratio, 1.0f / ratio);
  }
  view.SetMaxScale(kMaxViewScale);
  view.SetMinScale(kMinViewScale);
  view.SetMaxScreenRect(-2.0f, 2.0f, -2.0f, 2.0f);
  view.LoadIdentity();
  view.Scale(settings.scale, settings.scale);
  view.AdjustTranslate(settings.offset_x, settings.offset_y);

  CubismMatrix44 projection;
  projection.LoadIdentity();
  auto model_matrix_values_copy = model_matrix_values;
  CubismMatrix44 model_matrix;
  model_matrix.SetMatrix(model_matrix_values_copy.data());

  const bool wide_canvas_portrait =
      model_canvas_width > 1.0f && width < height;
  if (wide_canvas_portrait) {
    const float normalized_width = 2.0f / model_canvas_width;
    model_matrix.Scale(normalized_width, normalized_width);
  }

  if (wide_canvas_portrait) {
    projection.Scale(1.0f, ratio);
  } else {
    projection.Scale(1.0f / ratio, 1.0f);
  }
  projection.MultiplyByMatrix(&view);
  projection.MultiplyByMatrix(&model_matrix);

  std::copy_n(projection.GetArray(), output.size(), output.begin());
  return true;
}

}  // namespace ag99::live2d
