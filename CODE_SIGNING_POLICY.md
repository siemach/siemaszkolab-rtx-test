# Code Signing Policy

This program uses free code signing provided by [SignPath.io](https://signpath.io),
certificate by [SignPath Foundation](https://signpath.org).

## Project

- **Project:** SiemaszkoLab RTX Test
- **Maintainer / committer:** Konrad Siemaszko (SiemaszkoLab), GitHub `@siemach`
- **Repository:** this repository (public, open source)

## How builds are produced and signed

- Every released Windows binary is built **only** by this repository's GitHub
  Actions workflow (`.github/workflows/release.yml`), on a GitHub-hosted
  `windows-latest` runner, from the exact tagged commit.
- The build is **not** signed on a developer machine. The unsigned artifact is
  submitted to SignPath from CI, signed there, and the signed artifact is
  attached to the GitHub Release.
- All maintainers with write/release access use multi-factor authentication
  (MFA) on GitHub and on SignPath.

## What the signed program does

- Runs a local-only web panel bound to `127.0.0.1`.
- Reads GPU telemetry (via `nvidia-smi` / NVML) and runs a VRAM test
  (`memtest_vulkan`, Apache-2.0).
- The only outbound network request is an **optional** update check that
  downloads a JSON manifest from `https://siemaszko.info/updates/rtx-test/`.
  No telemetry, no personal data is sent.

## Privacy

The program does not collect, store, or transmit any personal data.

## Reporting problems

Open an issue in this repository, or contact the maintainer via the
SiemaszkoLab channel: https://www.youtube.com/@SiemaszkoLab
