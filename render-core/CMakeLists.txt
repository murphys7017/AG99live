cmake_minimum_required(VERSION 3.20)

file(READ "${CMAKE_CURRENT_SOURCE_DIR}/../VERSION" AG99_PRODUCT_VERSION)
string(STRIP "${AG99_PRODUCT_VERSION}" AG99_PRODUCT_VERSION)
if(NOT AG99_PRODUCT_VERSION MATCHES "^[0-9]+\\.[0-9]+\\.[0-9]+$")
  message(FATAL_ERROR
    "Root VERSION must contain a semantic product version (x.y.z), got: ${AG99_PRODUCT_VERSION}")
endif()
project(ag99_render_core VERSION ${AG99_PRODUCT_VERSION} LANGUAGES CXX)

if(NOT WIN32)
  message(FATAL_ERROR "render-core currently supports Windows only")
endif()

set(CUBISM_SDK_ROOT "" CACHE PATH
  "CubismSdkForNative root directory")
if(NOT CUBISM_SDK_ROOT)
  message(FATAL_ERROR
    "Set -DCUBISM_SDK_ROOT=<path to CubismSdkForNative-5-r.5>")
endif()

set(CUBISM_CORE_PATH "${CUBISM_SDK_ROOT}/Core")
set(CUBISM_FRAMEWORK_PATH "${CUBISM_SDK_ROOT}/Framework")
set(DIRECTXTK_PATH "${CUBISM_SDK_ROOT}/Samples/D3D11/thirdParty/DirectXTK")
set(CUBISM_SHADER_PATH
  "${CUBISM_FRAMEWORK_PATH}/src/Rendering/D3D11/Shaders")
set(AG99_RUNTIME_ROOT
  "${CMAKE_CURRENT_SOURCE_DIR}/../runtime-core")
option(AG99_RENDER_BUILD_TESTS "Build Native settings smoke tests" ON)

if(NOT EXISTS "${CUBISM_CORE_PATH}/include/Live2DCubismCore.h")
  message(FATAL_ERROR "Cubism Core was not found under ${CUBISM_CORE_PATH}")
endif()
if(NOT EXISTS "${DIRECTXTK_PATH}/Inc")
  message(FATAL_ERROR "DirectXTK was not found under ${DIRECTXTK_PATH}")
endif()
if(NOT EXISTS "${CUBISM_SHADER_PATH}/CubismEffect.fx")
  message(FATAL_ERROR "Cubism D3D11 shaders were not found under ${CUBISM_SHADER_PATH}")
endif()

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
set(CMAKE_CONFIGURATION_TYPES Debug Release CACHE STRING "" FORCE)
set(CMAKE_MSVC_RUNTIME_LIBRARY "MultiThreaded$<$<CONFIG:Debug>:Debug>DLL")

add_library(ag99_cubism_core STATIC IMPORTED GLOBAL)
set_target_properties(ag99_cubism_core PROPERTIES
  IMPORTED_LOCATION_DEBUG
    "${CUBISM_CORE_PATH}/lib/windows/x86_64/143/Live2DCubismCore_MDd.lib"
  IMPORTED_LOCATION_RELEASE
    "${CUBISM_CORE_PATH}/lib/windows/x86_64/143/Live2DCubismCore_MD.lib"
  INTERFACE_INCLUDE_DIRECTORIES "${CUBISM_CORE_PATH}/include"
)

add_library(ag99_directxtk STATIC IMPORTED GLOBAL)
set_target_properties(ag99_directxtk PROPERTIES
  IMPORTED_LOCATION_DEBUG
    "${DIRECTXTK_PATH}/Bin/Desktop_2022/x64/Debug/DirectXTK.lib"
  IMPORTED_LOCATION_RELEASE
    "${DIRECTXTK_PATH}/Bin/Desktop_2022/x64/Release/DirectXTK.lib"
  INTERFACE_INCLUDE_DIRECTORIES "${DIRECTXTK_PATH}/Inc"
)

add_executable(ag99-render-host WIN32
  src/main.cpp
  src/settings_controller.cpp
  src/json_utils.cpp
  src/motion_compiler.cpp
  src/motion_scheduler.cpp
  src/microphone_capture.cpp
  src/native_input_runtime.cpp
  src/desktop_capture.cpp
  src/desktop_presence_runtime.cpp
  src/bilibili_live_runtime.cpp
  src/audio_runtime.cpp
  src/native_playback_runtime.cpp
  src/native_runtime_coordinator.cpp
  src/native_transport.cpp
  src/native_host.cpp
  src/native_model.cpp
  src/spout_output.cpp
  src/audio_source.cpp
  src/audio_wav.cpp
  src/speech_signal.cpp
  src/tray_controller.cpp
  src/input_text.cpp
  src/input_overlay_state.cpp
  src/input_overlay_paint.cpp
  src/input_overlay_button_paint.cpp
  src/input_overlay_controls.cpp
  src/input_overlay_view.cpp
  src/input_overlay_resources.cpp
)

add_subdirectory("${AG99_RUNTIME_ROOT}"
  "${CMAKE_CURRENT_BINARY_DIR}/runtime-core"
  EXCLUDE_FROM_ALL)

if(AG99_RENDER_BUILD_TESTS)
  enable_testing()
  add_executable(ag99-native-settings-smoke
    tests/settings_controller_smoke.cpp
    src/settings_controller.cpp
    src/spout_output.cpp
  )
  target_include_directories(ag99-native-settings-smoke PRIVATE
    "${CMAKE_CURRENT_SOURCE_DIR}/include"
  )
  target_link_libraries(ag99-native-settings-smoke PRIVATE ag99_runtime_core)
  add_test(NAME ag99-native-settings-smoke COMMAND ag99-native-settings-smoke)

  add_executable(ag99-native-motion-smoke
    tests/motion_scheduler_smoke.cpp
    src/json_utils.cpp
    src/motion_compiler.cpp
    src/motion_scheduler.cpp
  )
  target_include_directories(ag99-native-motion-smoke PRIVATE
    "${CMAKE_CURRENT_SOURCE_DIR}/include"
  )
  target_compile_definitions(ag99-native-motion-smoke PRIVATE NOMINMAX)
  target_link_libraries(ag99-native-motion-smoke PRIVATE ag99_runtime_core)
  add_test(NAME ag99-native-motion-smoke COMMAND ag99-native-motion-smoke)
endif()

set(FRAMEWORK_SOURCE D3D11)
add_subdirectory("${CUBISM_FRAMEWORK_PATH}"
  "${CMAKE_CURRENT_BINARY_DIR}/cubism-framework")
set_target_properties(Framework PROPERTIES EXCLUDE_FROM_ALL TRUE)
target_include_directories(Framework PUBLIC "${DIRECTXTK_PATH}/Inc")
target_link_libraries(Framework PRIVATE
  ag99_cubism_core
  ag99_directxtk
  d3d11
  d3dcompiler
)

add_library(ag99_live2d_renderer_core STATIC
  src/d3d11_composition_surface.cpp
  src/d3d11_renderer.cpp
  src/projection_policy.cpp
  src/log.cpp
)
target_include_directories(ag99_live2d_renderer_core
  PUBLIC "${CMAKE_CURRENT_SOURCE_DIR}/include"
  PRIVATE
    "${CUBISM_CORE_PATH}/include"
    "${CUBISM_FRAMEWORK_PATH}/src"
    "${DIRECTXTK_PATH}/Inc"
)
target_compile_definitions(ag99_live2d_renderer_core PRIVATE
  UNICODE
  _UNICODE
  NOMINMAX
  WIN32_LEAN_AND_MEAN
)
target_link_libraries(ag99_live2d_renderer_core PUBLIC
  Framework
  ag99_cubism_core
  ag99_directxtk
  d3d11
  d3dcompiler
  dcomp
  dxgi
)

add_executable(ag99-live2d-static-preview WIN32
  src/static_preview_main.cpp
)
target_compile_definitions(ag99-live2d-static-preview PRIVATE
  UNICODE
  _UNICODE
  NOMINMAX
  WIN32_LEAN_AND_MEAN
  AG99_CUBISM_SHADER_DIR="${CUBISM_SHADER_PATH}"
)
target_include_directories(ag99-live2d-static-preview PRIVATE
  "${CMAKE_CURRENT_SOURCE_DIR}/include"
  "${CUBISM_CORE_PATH}/include"
  "${CUBISM_FRAMEWORK_PATH}/src"
  "${DIRECTXTK_PATH}/Inc"
)
target_link_libraries(ag99-live2d-static-preview PRIVATE
  ag99_live2d_renderer_core
  shell32
  ole32
  windowscodecs
)
add_custom_command(TARGET ag99-live2d-static-preview POST_BUILD
  COMMAND ${CMAKE_COMMAND} -E make_directory
    "$<TARGET_FILE_DIR:ag99-live2d-static-preview>/FrameworkShaders"
  COMMAND ${CMAKE_COMMAND} -E copy_directory
    "${CUBISM_SHADER_PATH}"
    "$<TARGET_FILE_DIR:ag99-live2d-static-preview>/FrameworkShaders"
  COMMENT "Copying Cubism D3D11 shaders for the static preview")

target_compile_definitions(ag99-render-host PRIVATE
  UNICODE
  _UNICODE
  NOMINMAX
  WIN32_LEAN_AND_MEAN
  AG99_CUBISM_SHADER_DIR="${CUBISM_SHADER_PATH}"
)
target_include_directories(ag99-render-host PRIVATE
  "${CMAKE_CURRENT_SOURCE_DIR}/include"
  "${CUBISM_CORE_PATH}/include"
  "${CUBISM_FRAMEWORK_PATH}/src"
  "${DIRECTXTK_PATH}/Inc"
)
target_link_libraries(ag99-render-host PRIVATE
  Framework
  ag99_live2d_renderer_core
  ag99_cubism_core
  ag99_runtime_core
  shell32
  imm32
  winmm
  winhttp
  windowscodecs
  ole32
)

set(AG99_SPOUT_RESOURCE_DIR
  "${CMAKE_CURRENT_SOURCE_DIR}/../frontend/resources/spout")
if(EXISTS "${AG99_SPOUT_RESOURCE_DIR}/AG99liveSpoutSender.exe")
  add_custom_command(TARGET ag99-render-host POST_BUILD
    COMMAND ${CMAKE_COMMAND} -E make_directory
      "$<TARGET_FILE_DIR:ag99-render-host>/spout"
    COMMAND ${CMAKE_COMMAND} -E copy_directory
      "${AG99_SPOUT_RESOURCE_DIR}"
      "$<TARGET_FILE_DIR:ag99-render-host>/spout"
    COMMENT "Copying optional Native Spout sender resources")
endif()
