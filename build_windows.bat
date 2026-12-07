@echo off
REM ============================================================
REM  SiemaszkoLab RTX Test - build one-file .exe (Windows)
REM  Wymaga: Python 3.11
REM ============================================================
cd /d "%~dp0"

echo [1/3] Zaleznosci...
python -m pip install -r requirements.txt || (echo [BLAD] pip/python? & pause & exit /b 1)

if not exist memtest_vulkan.exe (
  echo [2/3] Pobieram memtest_vulkan ^(Apache-2.0^)...
  curl -L -o memtest_vulkan.zip https://github.com/GpuZelenograd/memtest_vulkan/releases/latest/download/memtest_vulkan_win64.zip || (echo [BLAD] pobieranie & pause & exit /b 1)
  tar -xf memtest_vulkan.zip memtest_vulkan.exe
)

echo [3/3] Buduje SiemaszkoLab-RTX-Test.exe ...
python -m PyInstaller --onefile --noconsole --noupx ^
  --name "SiemaszkoLab-RTX-Test" --icon avatar.ico --version-file version_info.txt ^
  --add-data "index.html;." --add-data "memtest_vulkan.exe;." ^
  server.py

echo.
echo GOTOWE: dist\SiemaszkoLab-RTX-Test.exe
pause
