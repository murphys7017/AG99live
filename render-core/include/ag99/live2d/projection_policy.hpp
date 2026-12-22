#pragma once

#include <array>
#include <cstdint>

namespace ag99::live2d {

struct ProjectionSettings {
  float scale = 1.0f;
  float offset_x = 0.0f;
  float offset_y = 0.0f;
};

class ProjectionPolicy final {
public:
  static bool BuildMvp(
      std::uint32_t width,
      std::uint32_t height,
      float model_canvas_width,
      const std::array<float, 16>& model_matrix,
      ProjectionSettings settings,
      std::array<float, 16>& output) noexcept;
};

}  // namespace ag99::live2d
