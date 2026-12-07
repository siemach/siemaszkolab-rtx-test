# SiemaszkoLab RTX Test

A simple, safe, local GPU health-check tool for NVIDIA cards (GTX / RTX).
It opens a small desktop panel that stress-tests VRAM, watches temperature,
power draw, clocks and throttling headroom, and gives a plain verdict —
**CARD OK / ERROR DETECTED** — with a savable HTML report you can send to a
repair shop.

> Prosty, bezpieczny, lokalny test sprawności kart NVIDIA. Sprawdza pamięć
> VRAM, temperaturę, pobór mocy i throttling, wystawia werdykt i raport HTML.

- **100% local.** It runs a panel only on your own computer (`127.0.0.1`) and
  sends nothing to the internet (except an optional update check to
  `siemaszko.info`).
- **No installation.** A single `.exe`, opened as its own application window
  (Edge/Chrome in `--app` mode), not a browser tab.
- **7 languages**, auto-updater, fan info + fan speed control, "no card = no
  test" guard.

Download the ready-to-run build: **https://siemaszko.info/tools/rtx-test**

## What it uses

- GPU metrics via NVIDIA's `nvidia-smi` and NVML.
- VRAM stress via [`memtest_vulkan`](https://github.com/GpuZelenograd/memtest_vulkan)
  (Apache-2.0), fetched at build time — not committed here.
- Packaged with [PyInstaller](https://pyinstaller.org/) (one file).

## Build it yourself (Windows)

Requirements: Python 3.11 (3.12 is avoided intentionally).

```bat
pip install -r requirements.txt
REM download the Windows build of memtest_vulkan and save it as memtest_vulkan.exe
REM (from https://github.com/GpuZelenograd/memtest_vulkan/releases ; the *.exe asset)
gh release download --repo GpuZelenograd/memtest_vulkan --pattern "*.exe" --output memtest_vulkan.exe
pyinstaller --onefile --noconsole --noupx ^
  --name "SiemaszkoLab-RTX-Test" --icon avatar.ico --version-file version_info.txt ^
  --add-data "index.html;." --add-data "memtest_vulkan.exe;." server.py
```

The result is `dist/SiemaszkoLab-RTX-Test.exe`.

## Releases are signed

Official Windows builds published from this repository's GitHub Actions are
code-signed. See [CODE_SIGNING_POLICY.md](CODE_SIGNING_POLICY.md).

This program uses free code signing provided by [SignPath.io](https://signpath.io),
certificate by [SignPath Foundation](https://signpath.org).

## License

[MIT](LICENSE) © Konrad Siemaszko (SiemaszkoLab).
