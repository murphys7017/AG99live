#include <windows.h>
#include <shellapi.h>

#include <CubismFramework.hpp>
#include <CubismModelSettingJson.hpp>
#include <Model/CubismUserModel.hpp>

#include <algorithm>
#include <cstdint>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <limits>
#include <memory>
#include <string>
#include <string_view>
#include <system_error>
#include <vector>

#include <malloc.h>

#include "ag99/live2d/d3d11_composition_surface.hpp"
#include "ag99/live2d/d3d11_renderer.hpp"

namespace {

using namespace Live2D::Cubism::Framework;

constexpr wchar_t kWindowClassName[] = L"AG99liveStaticPreviewWindow";
constexpr wchar_t kWindowTitle[] = L"AG99live Live2D Static Preview";
constexpr UINT kWindowWidth = 640;
constexpr UINT kWindowHeight = 820;

class Allocator final : public ICubismAllocator {
public:
  void* Allocate(const csmSizeType size) override {
    return std::malloc(size);
  }

  void Deallocate(void* memory) override {
    std::free(memory);
  }

  void* AllocateAligned(const csmSizeType size, const csmUint32 alignment)
      override {
    return _aligned_malloc(size, std::max<csmUint32>(alignment, 1));
  }

  void DeallocateAligned(void* memory) override {
    _aligned_free(memory);
  }
};

Allocator g_allocator;

#ifndef AG99_CUBISM_SHADER_DIR
#define AG99_CUBISM_SHADER_DIR ""
#endif

const std::filesystem::path g_shader_directory = AG99_CUBISM_SHADER_DIR;

void LogCubismMessage(const csmChar* message) {
  if (message) {
    std::cerr << "[cubism] " << message << '\n';
  }
}

const std::filesystem::path& ExecutableDirectory() {
  static const std::filesystem::path directory = [] {
    std::wstring buffer(32768, L'\0');
    const DWORD length = GetModuleFileNameW(
        nullptr, buffer.data(), static_cast<DWORD>(buffer.size()));
    if (length == 0 || static_cast<std::size_t>(length) >= buffer.size()) {
      return std::filesystem::path{};
    }
    buffer.resize(length);
    return std::filesystem::path(buffer).parent_path();
  }();
  return directory;
}

bool ReadBytes(
    const std::filesystem::path& path,
    std::vector<csmByte>& output) {
  std::ifstream file(path, std::ios::binary | std::ios::ate);
  if (!file) {
    return false;
  }

  const auto length = static_cast<std::streamoff>(file.tellg());
  if (length <= 0
      || static_cast<std::uint64_t>(length)
          > static_cast<std::uint64_t>(
              std::numeric_limits<csmSizeInt>::max())) {
    return false;
  }

  output.resize(static_cast<std::size_t>(length));
  file.seekg(0, std::ios::beg);
  return static_cast<bool>(file.read(
      reinterpret_cast<char*>(output.data()), length));
}

csmByte* LoadFile(const std::string path, csmSizeInt* size) {
  if (!size) {
    return nullptr;
  }
  *size = 0;

  std::filesystem::path resolved_path = std::filesystem::u8path(path);
  constexpr std::string_view shader_prefix = "FrameworkShaders/";
  if (path.starts_with(shader_prefix)) {
    const auto relative_path =
        std::filesystem::u8path(path.substr(shader_prefix.size()));
    const auto local_path = ExecutableDirectory() / "FrameworkShaders"
        / relative_path;
    std::vector<csmByte> bytes;
    if (!ReadBytes(local_path, bytes)
        && !ReadBytes(g_shader_directory / relative_path, bytes)) {
      return nullptr;
    }
    auto* result = static_cast<csmByte*>(std::malloc(bytes.size()));
    if (!result) {
      return nullptr;
    }
    std::copy(bytes.begin(), bytes.end(), result);
    *size = static_cast<csmSizeInt>(bytes.size());
    return result;
  }

  std::vector<csmByte> bytes;
  if (!ReadBytes(resolved_path, bytes)) {
    return nullptr;
  }
  auto* result = static_cast<csmByte*>(std::malloc(bytes.size()));
  if (!result) {
    return nullptr;
  }
  std::copy(bytes.begin(), bytes.end(), result);
  *size = static_cast<csmSizeInt>(bytes.size());
  return result;
}

void ReleaseFile(csmByte* buffer) {
  std::free(buffer);
}

bool StartCubism(ID3D11Device* device) {
  static CubismFramework::Option option{};
  option = CubismFramework::Option{};
  option.LogFunction = LogCubismMessage;
  option.LoadFileFunction = LoadFile;
  option.ReleaseBytesFunction = ReleaseFile;
  option.LoggingLevel = CubismFramework::Option::LogLevel_Info;
  if (!CubismFramework::StartUp(&g_allocator, &option)) {
    return false;
  }

  CubismFramework::Initialize();
  ag99::live2d::D3D11Renderer::ConfigureDevice(device);
  return true;
}

void StopCubism() {
  ag99::live2d::D3D11Renderer::ReleaseDeviceResources();
  if (CubismFramework::IsInitialized()) {
    CubismFramework::Dispose();
  }
  CubismFramework::CleanUp();
}

class StaticModelInstance final : public CubismUserModel {
public:
  bool Load(
      const std::filesystem::path& model_json,
      ID3D11Device* device,
      ID3D11DeviceContext* context,
      std::string& error) {
    std::vector<csmByte> setting_bytes;
    if (!ReadBytes(model_json, setting_bytes)) {
      error = "Could not read model3.json.";
      return false;
    }

    CubismModelSettingJson setting(
        setting_bytes.data(), static_cast<csmSizeInt>(setting_bytes.size()));
    const char* moc_name = setting.GetModelFileName();
    if (!moc_name || moc_name[0] == '\0') {
      error = "model3.json does not declare a MOC3 file.";
      return false;
    }

    const auto model_directory = model_json.parent_path();
    const auto moc_path =
        model_directory / std::filesystem::u8path(moc_name);
    std::vector<csmByte> moc_bytes;
    if (!ReadBytes(moc_path, moc_bytes)) {
      error = "Could not read the model MOC3 file.";
      return false;
    }

    LoadModel(moc_bytes.data(), static_cast<csmSizeInt>(moc_bytes.size()));
    if (!GetModel()) {
      error = "Cubism could not create a model from the MOC3 file.";
      return false;
    }

    if (!renderer_.Initialize(
            *this, setting, device, context, model_directory,
            kWindowWidth, kWindowHeight)) {
      error = "Cubism D3D11 renderer or model textures could not be initialized.";
      return false;
    }

    GetModel()->Update();
    return true;
  }

  void Draw() {
    renderer_.Draw();
  }

private:
  ag99::live2d::D3D11Renderer renderer_;
};

LRESULT CALLBACK WindowProcedure(
    HWND window,
    UINT message,
    WPARAM wparam,
    LPARAM lparam) {
  switch (message) {
    case WM_NCHITTEST:
      return HTCAPTION;
    case WM_ERASEBKGND:
      return 1;
    case WM_DESTROY:
      PostQuitMessage(0);
      return 0;
    default:
      return DefWindowProcW(window, message, wparam, lparam);
  }
}

std::filesystem::path FindDefaultModelPath() {
  auto directory = ExecutableDirectory();
  const std::filesystem::path relative_model =
      L"astrbot_plugin_ag99live_adapter/live2ds/Mk6_1.0/Mk6.model3.json";
  while (!directory.empty()) {
    const auto candidate = directory / relative_model;
    std::error_code error;
    if (std::filesystem::is_regular_file(candidate, error)) {
      return candidate;
    }
    const auto parent = directory.parent_path();
    if (parent == directory) {
      break;
    }
    directory = parent;
  }
  return {};
}

std::filesystem::path ModelPathFromCommandLine() {
  int argument_count = 0;
  LPWSTR* arguments =
      CommandLineToArgvW(GetCommandLineW(), &argument_count);
  std::filesystem::path result;
  if (arguments && argument_count > 1) {
    result = arguments[1];
  }
  if (arguments) {
    LocalFree(arguments);
  }
  return result.empty() ? FindDefaultModelPath() : result;
}

int Run(HINSTANCE instance, const std::filesystem::path& model_json) {
  WNDCLASSEXW window_class{};
  window_class.cbSize = sizeof(window_class);
  window_class.hInstance = instance;
  window_class.lpfnWndProc = WindowProcedure;
  window_class.lpszClassName = kWindowClassName;
  window_class.hCursor = LoadCursorW(nullptr, IDC_ARROW);
  if (!RegisterClassExW(&window_class)) {
    MessageBoxW(nullptr, L"Could not register the preview window.",
                kWindowTitle, MB_OK | MB_ICONERROR);
    return 1;
  }

  const int screen_width = GetSystemMetrics(SM_CXSCREEN);
  const int screen_height = GetSystemMetrics(SM_CYSCREEN);
  const int left = (screen_width - static_cast<int>(kWindowWidth)) / 2;
  const int top = (screen_height - static_cast<int>(kWindowHeight)) / 2;
  HWND window = CreateWindowExW(
      WS_EX_TOOLWINDOW | WS_EX_TOPMOST,
      kWindowClassName,
      kWindowTitle,
      WS_POPUP,
      left,
      top,
      static_cast<int>(kWindowWidth),
      static_cast<int>(kWindowHeight),
      nullptr,
      nullptr,
      instance,
      nullptr);
  if (!window) {
    UnregisterClassW(kWindowClassName, instance);
    MessageBoxW(nullptr, L"Could not create the preview window.",
                kWindowTitle, MB_OK | MB_ICONERROR);
    return 1;
  }

  ag99::live2d::D3D11CompositionSurface surface;
  HRESULT result = surface.Initialize(window, kWindowWidth, kWindowHeight);
  if (FAILED(result)) {
    DestroyWindow(window);
    UnregisterClassW(kWindowClassName, instance);
    MessageBoxW(nullptr, L"Could not initialize the D3D11 composition surface.",
                kWindowTitle, MB_OK | MB_ICONERROR);
    return 1;
  }

  if (!StartCubism(surface.Device())) {
    surface.Shutdown();
    DestroyWindow(window);
    UnregisterClassW(kWindowClassName, instance);
    MessageBoxW(nullptr, L"Could not initialize Cubism Native.",
                kWindowTitle, MB_OK | MB_ICONERROR);
    return 1;
  }

  int exit_code = 0;
  {
    StaticModelInstance model;
    std::string error;
    if (!model.Load(
            model_json, surface.Device(), surface.Context(), error)) {
      MessageBoxA(nullptr, error.c_str(), "AG99live Live2D Static Preview",
                  MB_OK | MB_ICONERROR);
      exit_code = 1;
    } else {
      result = surface.BeginFrame();
      if (SUCCEEDED(result)) {
        model.Draw();
        result = surface.Present(1, 0);
      }
      if (FAILED(result)) {
        MessageBoxW(nullptr, L"Could not draw the initial model frame.",
                    kWindowTitle, MB_OK | MB_ICONERROR);
        exit_code = 1;
      } else {
        ShowWindow(window, SW_SHOWNOACTIVATE);
        UpdateWindow(window);

        MSG message{};
        BOOL message_result = 0;
        while ((message_result = GetMessageW(&message, nullptr, 0, 0)) > 0) {
          TranslateMessage(&message);
          DispatchMessageW(&message);
        }
        if (message_result < 0) {
          exit_code = 1;
        }
      }
    }
  }

  StopCubism();
  surface.Shutdown();
  if (IsWindow(window)) {
    DestroyWindow(window);
  }
  UnregisterClassW(kWindowClassName, instance);
  return exit_code;
}

}  // namespace

int WINAPI wWinMain(HINSTANCE instance, HINSTANCE, PWSTR, int) {
  const HRESULT com_result = CoInitializeEx(nullptr, COINIT_MULTITHREADED);
  if (FAILED(com_result) && com_result != RPC_E_CHANGED_MODE) {
    MessageBoxW(nullptr, L"COM initialization failed.", kWindowTitle,
                MB_OK | MB_ICONERROR);
    return 1;
  }

  const auto model_json = ModelPathFromCommandLine();
  int result = 1;
  if (!model_json.empty()) {
    result = Run(instance, model_json);
  } else {
    MessageBoxW(nullptr,
                L"Could not find Mk6.model3.json. Pass a model3.json path "
                L"as the first argument.",
                kWindowTitle, MB_OK | MB_ICONERROR);
  }

  if (SUCCEEDED(com_result)) {
    CoUninitialize();
  }
  return result;
}
