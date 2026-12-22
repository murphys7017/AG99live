#include <windows.h>
#include <shellapi.h>

#include <CubismFramework.hpp>
#include <CubismModelSettingJson.hpp>
#include <Math/CubismModelMatrix.hpp>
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
#include "ag99/live2d/log.hpp"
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
      UINT width,
      UINT height,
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

    csmMap<csmString, csmFloat32> layout;
    setting.GetLayoutMap(layout);
    GetModelMatrix()->SetupFromLayout(layout);

    if (!renderer_.Initialize(
            *this, setting, device, context, model_directory,
            width, height)) {
      error = "Cubism D3D11 renderer or model textures could not be initialized.";
      return false;
    }

    GetModel()->Update();
    return true;
  }

  void Draw() {
    renderer_.Draw();
  }

  void Resize(UINT width, UINT height) noexcept {
    renderer_.Resize(width, height);
  }

private:
  ag99::live2d::D3D11Renderer renderer_;
};

struct PreviewWindowState {
  ag99::live2d::D3D11CompositionSurface* surface = nullptr;
  StaticModelInstance* model = nullptr;
  bool ready = false;
  HRESULT failure = S_OK;
};

HRESULT DrawPreviewFrame(PreviewWindowState& state) {
  if (!state.ready || !state.surface || !state.model) {
    return S_FALSE;
  }

  HRESULT result = state.surface->BeginFrame();
  if (SUCCEEDED(result)) {
    state.model->Draw();
    result = state.surface->Present(1, 0);
  }
  if (FAILED(result)) {
    state.failure = result;
    state.ready = false;
  }
  return result;
}

LRESULT CALLBACK WindowProcedure(
    HWND window,
    UINT message,
    WPARAM wparam,
    LPARAM lparam) {
  switch (message) {
    case WM_NCCREATE: {
      const auto* create_info =
          reinterpret_cast<const CREATESTRUCTW*>(lparam);
      SetWindowLongPtrW(
          window,
          GWLP_USERDATA,
          reinterpret_cast<LONG_PTR>(create_info->lpCreateParams));
      return TRUE;
    }
    case WM_ERASEBKGND:
      return 1;
    case WM_SIZE: {
      auto* state = reinterpret_cast<PreviewWindowState*>(
          GetWindowLongPtrW(window, GWLP_USERDATA));
      if (!state || !state->ready || wparam == SIZE_MINIMIZED) {
        return 0;
      }

      const UINT width = LOWORD(lparam);
      const UINT height = HIWORD(lparam);
      if (width == 0 || height == 0) {
        return 0;
      }
      const HRESULT result = state->surface->Resize(width, height);
      if (FAILED(result)) {
        state->failure = result;
        state->ready = false;
        PostMessageW(window, WM_CLOSE, 0, 0);
        return 0;
      }
      state->model->Resize(width, height);
      InvalidateRect(window, nullptr, FALSE);
      return 0;
    }
    case WM_DPICHANGED: {
      const auto* suggested_rect =
          reinterpret_cast<const RECT*>(lparam);
      if (suggested_rect) {
        SetWindowPos(
            window,
            nullptr,
            suggested_rect->left,
            suggested_rect->top,
            suggested_rect->right - suggested_rect->left,
            suggested_rect->bottom - suggested_rect->top,
            SWP_NOZORDER | SWP_NOACTIVATE);
      }
      return 0;
    }
    case WM_PAINT: {
      PAINTSTRUCT paint{};
      const HDC device_context = BeginPaint(window, &paint);
      auto* state = reinterpret_cast<PreviewWindowState*>(
          GetWindowLongPtrW(window, GWLP_USERDATA));
      if (!state || !state->ready) {
        RECT client_rect{};
        GetClientRect(window, &client_rect);
        const HBRUSH brush = CreateSolidBrush(RGB(8, 9, 12));
        FillRect(device_context, &client_rect, brush);
        DeleteObject(brush);
      } else if (FAILED(DrawPreviewFrame(*state))) {
        PostMessageW(window, WM_CLOSE, 0, 0);
      }
      EndPaint(window, &paint);
      return 0;
    }
    case WM_CLOSE: {
      auto* state = reinterpret_cast<PreviewWindowState*>(
          GetWindowLongPtrW(window, GWLP_USERDATA));
      if (state) {
        state->ready = false;
      }
      DestroyWindow(window);
      return 0;
    }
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
  std::cerr << "preview: model path=" << model_json.string() << '\n';
  ag99::live2d::D3D11CompositionSurface surface;
  PreviewWindowState window_state;
  window_state.surface = &surface;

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
  RECT window_rect{
      0, 0, static_cast<LONG>(kWindowWidth), static_cast<LONG>(kWindowHeight)};
  constexpr DWORD window_style = WS_OVERLAPPEDWINDOW;
  if (!AdjustWindowRect(&window_rect, window_style, FALSE)) {
    UnregisterClassW(kWindowClassName, instance);
    MessageBoxW(nullptr, L"Could not calculate the preview window size.",
                kWindowTitle, MB_OK | MB_ICONERROR);
    return 1;
  }
  const int outer_width = window_rect.right - window_rect.left;
  const int outer_height = window_rect.bottom - window_rect.top;
  const int left = (screen_width - outer_width) / 2;
  const int top = (screen_height - outer_height) / 2;
  HWND window = CreateWindowExW(
      WS_EX_APPWINDOW,
      kWindowClassName,
      kWindowTitle,
      window_style,
      left,
      top,
      outer_width,
      outer_height,
      nullptr,
      nullptr,
      instance,
      &window_state);
  if (!window) {
    UnregisterClassW(kWindowClassName, instance);
    MessageBoxW(nullptr, L"Could not create the preview window.",
                kWindowTitle, MB_OK | MB_ICONERROR);
    return 1;
  }

  // Show the host before loading the model. Mk6 contains two 8192px textures;
  // synchronous WIC/Cubism loading can take several seconds, and the user
  // should be able to see that the renderer has started during that phase.
  ShowWindow(window, SW_SHOWNOACTIVATE);
  UpdateWindow(window);
  std::cerr << "preview: window created\n";

  RECT client_rect{};
  if (!GetClientRect(window, &client_rect)) {
    DestroyWindow(window);
    UnregisterClassW(kWindowClassName, instance);
    MessageBoxW(nullptr, L"Could not read the preview window size.",
                kWindowTitle, MB_OK | MB_ICONERROR);
    return 1;
  }
  const UINT width = static_cast<UINT>(client_rect.right);
  const UINT height = static_cast<UINT>(client_rect.bottom);
  std::cerr << "preview: initializing D3D11 surface\n";
  HRESULT result = surface.Initialize(window, width, height);
  if (FAILED(result)) {
    DestroyWindow(window);
    UnregisterClassW(kWindowClassName, instance);
    MessageBoxW(nullptr, L"Could not initialize the D3D11 composition surface.",
                kWindowTitle, MB_OK | MB_ICONERROR);
    return 1;
  }
  std::cerr << "preview: D3D11 surface ready\n";

  if (!StartCubism(surface.Device())) {
    surface.Shutdown();
    DestroyWindow(window);
    UnregisterClassW(kWindowClassName, instance);
    MessageBoxW(nullptr, L"Could not initialize Cubism Native.",
                kWindowTitle, MB_OK | MB_ICONERROR);
    return 1;
  }
  std::cerr << "preview: Cubism ready\n";

  int exit_code = 0;
  {
    StaticModelInstance model;
    std::string error;
    std::cerr << "preview: loading model and textures\n";
    if (!model.Load(
            model_json,
            surface.Device(),
            surface.Context(),
            width,
            height,
            error)) {
      MessageBoxA(nullptr, error.c_str(), "AG99live Live2D Static Preview",
                  MB_OK | MB_ICONERROR);
      exit_code = 1;
    } else {
      window_state.model = &model;
      window_state.ready = true;
      SetWindowTextW(window, kWindowTitle);
      InvalidateRect(window, nullptr, FALSE);
      UpdateWindow(window);
      std::cerr << "preview: model ready\n";

      MSG message{};
      BOOL message_result = 0;
      while ((message_result = GetMessageW(&message, nullptr, 0, 0)) > 0) {
        TranslateMessage(&message);
        DispatchMessageW(&message);
      }
      if (message_result < 0 || FAILED(window_state.failure)) {
        exit_code = 1;
      }
    }
  }

  if (FAILED(window_state.failure)) {
    wchar_t message[128]{};
    swprintf_s(
        message,
        L"Preview rendering failed (0x%08lX).",
        static_cast<unsigned long>(window_state.failure));
    MessageBoxW(nullptr, message, kWindowTitle, MB_OK | MB_ICONERROR);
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
  ag99::live2d::LogInitialize(L"ag99-live2d-preview.log");
  ag99::live2d::LogCaptureStderr();
  std::cerr << "preview: process start\n";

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
