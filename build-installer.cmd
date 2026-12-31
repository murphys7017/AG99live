@echo off
setlocal

cd /d "%~dp0frontend"

where pnpm >nul 2>&1
if errorlevel 1 (
  echo [ERROR] pnpm was not found. Install pnpm 10.x and try again.
  pause
  exit /b 1
)

echo [1/2] Installing frontend dependencies...
call pnpm install --frozen-lockfile
if errorlevel 1 (
  echo [ERROR] pnpm install failed.
  pause
  exit /b 1
)

echo [2/2] Building the Windows installer...
call pnpm run package:win
if errorlevel 1 (
  echo [ERROR] Installer build failed.
  pause
  exit /b 1
)

echo.
echo Installer created in:
echo %CD%\release
start "" explorer.exe "%CD%\release"
pause
