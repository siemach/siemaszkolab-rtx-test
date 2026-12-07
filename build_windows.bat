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
  gh release download --repo GpuZelenograd/memtest_vulkan --pattern "*.exe" --output memtest_vulkan.exe || (echo [BLAD] pobierz recznie memtest_vulkan .exe z github.com/GpuZelenograd/memtest_vulkan/releases i zapisz jako memtest_vulkan.exe & pause & exit /b 1)
)

echo [3/3] Buduje SiemaszkoLab-RTX-Test.exe ...
python -m PyInstaller --onefile --noconsole --noupx ^
  --name "SiemaszkoLab-RTX-Test" --icon avatar.ico --version-file version_info.txt ^
  --add-data "index.html;." --add-data "memtest_vulkan.exe;." ^
  server.py

echo.
echo GOTOWE: dist\SiemaszkoLab-RTX-Test.exe
pause
