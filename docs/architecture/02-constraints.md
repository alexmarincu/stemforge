# 2. Constraints

These constraints shape the code; they are not preferences.

| Constraint | Consequence in the code |
|---|---|
| GPL-3.0-only with Corresponding Source | [`LICENSE`](../../LICENSE), generated [`THIRD_PARTY_NOTICES.md`](../../THIRD_PARTY_NOTICES.md) and [`SOURCE_OFFER.md`](../../SOURCE_OFFER.md), and a `LICENSES/` tree in every Bundle. |
| Python 3.14 only | `requires-python = ">=3.14,<3.15"` in [`pyproject.toml`](../../pyproject.toml); the frozen CPython is the only interpreter shipped (ADR [0020](../adr/0020-the-runtime-is-cpython-3-14.md)). |
| CPU-only torch | Torch is a direct dependency from the `pytorch-cpu` index, and both build scripts refuse a non-`+cpu` wheel. |
| Linux and Windows only, x86-64 with AVX2 | Preflight rejects other systems (exit 7); PyInstaller specs and packaging scripts exist only for these targets. |
| Host GTK 3, WebKitGTK 4.1, Soup 3, and GStreamer on Linux | The Bundle does not carry them; `run.sh` falls back to browser mode when the native stack is absent (ADR [0011](../adr/0011-the-linux-appimage-is-a-thin-host-dependent-wrapper.md)). |
| WebView2 and .NET Framework 4.8 on Windows | The Edge Chromium backend is asserted rather than allowing pywebview's legacy fallback; a missing runtime stops launch (exit 5). |
| No telemetry | The logger writes local files only; the diagnostics report is copy-only and never uploaded. |
| One public, non-age-gated YouTube video per import | The URL parser accepts one video id; playlists, channels, search pages, and cookies are rejected (ADR [0007](../adr/0007-youtube-import-is-pinned-and-cookie-free.md)). |
| Local Tracks capped at 30 minutes, YouTube at 15 | Import refuses longer audio after probing; Separation is planned in bounded blocks (ADR [0008](../adr/0008-separation-blocks-and-30-minute-cap.md)). |
| 8 GB RAM and 20 GB free disk recommended | Separation blocks hold peak memory near 2.7 GiB; preflight warns below 8 GiB RAM and 20 GiB disk, and flags 2 GiB disk as the hard floor. The default cache cap is 8 GiB. |

[Architecture index](../../ARCHITECTURE.md)
