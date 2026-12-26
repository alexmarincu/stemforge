# 7. Deployment View

## 7.1 Bundle shapes

Two onedir Bundle trees produce five user-facing distribution files.

| Asset | Platform | Shape | What it carries |
|---|---|---|---|
| `Warblekit-<ver>-linux-x86_64.tar.gz` | Linux | Primary portable Bundle | Frozen launcher, `_internal/`, `vendor/`, `LICENSES/`, licence and notice files, `run.sh`. |
| `Warblekit-<ver>-linux-x86_64.tar.zst` | Linux | Same tree, zstd-compressed | Identical payload; a smaller download for hosts with `zstd`. |
| `Warblekit-<ver>-linux-x86_64.AppImage` | Linux | Thin wrapper | The same onedir tree at `usr/lib/warblekit`, `AppRun`, a desktop entry, and a symlink; no GTK, WebKitGTK, or GStreamer. |
| `Warblekit-<ver>-win64-portable.zip` | Windows | Portable Bundle | Frozen launcher, `_internal/`, `vendor/`, licence tree, `README.txt`, and the WebView2 bootstrapper. |
| `Warblekit-<ver>-win64-setup.exe` | Windows | Per-user installer (Inno Setup) | The same tree plus the bootstrapper as a `dontcopy` file; per-user install, no administrator rights. |

Both trees share the same layout rule (ADR
[0010](../adr/0010-vendored-binaries-live-outside-the-frozen-payload.md)): `vendor/`
and the licence tree sit beside `_internal/`, never inside it. The Windows tree is the
same minus `run.sh`, with `Warblekit.exe` and `README.txt`. The runtime locale
catalogues under `warblekit/i18n/catalogs/` ship inside `_internal/` in both trees
because the UI runs on Windows; Windows installer messages and its language files
remain out of scope (ADR
[0018](../adr/0018-user-visible-copy-resolves-through-one-locale-catalog.md)).

```text
Warblekit-<ver>-linux-x86_64/
├── Warblekit
├── _internal/                CPython, torch, Demucs, NiceGUI, yt-dlp, assets
├── vendor/{ffmpeg,deno,rubberband}/
├── LICENSES/                 third-party licence texts
└── LICENSE, THIRD_PARTY_NOTICES.md, SOURCE_OFFER.md, run.sh, README.md
```

## 7.2 Build and release flow

```mermaid
flowchart LR
    src["Tagged source checkout"]
    lin["Linux onedir and Bundle root"]
    win["Windows onedir and Bundle root"]

    src --> lin
    src --> win
    lin --> tgz["tar.gz (primary)"]
    lin --> tzst["tar.zst"]
    lin --> appimg["thin AppImage"]
    win --> zip["portable ZIP"]
    win --> setup["per-user setup.exe"]
    tgz & tzst & appimg & zip & setup --> sums["SHA256SUMS"]
    src --> srcs["source archive"]
    src --> third["third-party sources"]
```

Linux also verifies the payload before compressing it: `verify_bundle.py` walks the
Bundle root, checks the vendor lock, the licence tree, the torch trim, and the size
budgets. The tar archives are deterministic (`SOURCE_DATE_EPOCH`, sorted members,
numeric owner). The AppImage uses a pinned `appimagetool` and type-2 runtime from
[`packaging/linux/appimage.lock.json`](../../packaging/linux/appimage.lock.json).

## 7.3 Vendor binaries and their licences

The vendor tree is pinned by [`packaging/vendor.lock.json`](../../packaging/vendor.lock.json):
per target, it records the archive URL, size, SHA-256, the files to extract, and each
extracted file's hash. `scripts/vendor-fetch.sh` (and the PowerShell equivalent) verifies
before use. Preflight additionally runs each tool and compares its reported version with
the lock. Archives whose upstream may prune or rotate (the FFmpeg-Builds build and the
WebView2 bootstrapper) are served from project-controlled release mirrors, with the
original download preserved as `upstream_url` in the lock. `scripts/check_pins.py`
cold-downloads every pinned vendor, AppImage, WebView2, and model artifact and verifies
its size and SHA-256; the weekly `pins.yml` workflow runs it and opens an issue on
failure. The weekly `release-rehearsal.yml` workflow runs the release-only licence,
release-notes, and third-party source-bundle path on the project interpreter without
touching a GitHub Release.

| Tool | Version | Licence | Notes |
|---|---|---|---|
| FFmpeg and ffprobe | `n9.1-55-g7b14643730` | GPL-3.0-or-later | Mirrored static GPL build from FFmpeg-Builds; the build configuration is recorded in `LICENSES/ffmpeg/BUILDINFO.txt`. |
| Rubber Band | 4.0.0 | GPL-2.0-or-later | CLI built from the pinned tag. |
| libsndfile | 1.2.2 | LGPL-2.1-or-later | Co-located with Rubber Band; the Linux loader needs `LD_LIBRARY_PATH` or the `$ORIGIN` rpath. |
| Deno | 2.9.8 | MIT | JavaScript runtime for yt-dlp's EJS support. |

Each component keeps its own licence and notice. `THIRD_PARTY_NOTICES.md` lists every
Python package, native component, and vendor archive with versions, licences, and
sources; `LICENSES/` holds the full texts. PyGObject is a Python wheel inside `_internal/`
rather than a vendor binary, and its notice is generated with the Python packages.

## 7.4 Model weights

The Separation models are separate downloads, not part of any Bundle (ADR
[0009](../adr/0009-demucs-weights-are-downloaded-not-bundled.md)). The pin lives in
`src/warblekit/models/models.lock.json`, schema 2: each model declares its Stem roles and
one or more weight files, and every file carries a bare filename, size, SHA-256, download
URL, source URL, and — for a bag member — the Stem it is designated to produce. A model's
total size is the sum of its files.

The durable layout under the data root is `<data>/models/<model>/<filename>` with one
`<filename>.partial` per file, and the marker `<data>/models/installed/<model>.json`.
The install Job appends to each partial with a `Range: bytes=<size>-` request when a
previous attempt left data, hashes while streaming, requires the pinned size and SHA-256,
and promotes each file with one `os.replace`. The marker is written once, after every
file verifies, and records every file's hash. A short partial stays for the next attempt;
a complete-but-wrong file is discarded. Before every Separation the store re-hashes every
file; a mismatch deletes that file and the model's marker, leaving other models verified.

The Settings dialog lists each pinned model with its installed state and the installed and
all-pin totals. An absent model can be downloaded ahead of a Separation through the same
install Job; an installed model's weights can be removed synchronously. Removal deletes
that model's weight files, partial downloads, and marker but never committed Stems or
Separations, and it is refused while a Job is queued or running.

## 7.5 Host dependencies and fallback

On Linux the Bundle does not carry GTK 3, WebKitGTK 4.1, Soup 3, GStreamer, or the C++
runtime. `run.sh` runs `--preflight --quiet` first:

- exit 3 (native window unavailable) or exit 4 (Preview unavailable) starts browser mode
  and prints the URL; every other non-zero exit stops the launch, so a damaged Bundle is
  not hidden behind a fallback; `WARBLEKIT_BROWSER=1` skips the native probe entirely.

Browser mode serves the same page on `http://127.0.0.1:8080`. The window configuration
sets `WEBKIT_DISABLE_DMABUF_RENDERER=1` by default on Linux to keep WebKitGTK off
the DMABUF path that paints a blank view on NVIDIA/X11 (WebKitGTK 2.52+); an
explicit user value wins. See
[ADR-0015](../adr/0015-linux-disables-the-webkit-dmabuf-renderer.md) and
[the verification record](../verification/linux-white-window.md).

## 7.6 Writable data

All runtime writes go through `AppPaths`. The six roots are created with mode `0700`;
construction never touches disk.

| Root | Linux default | Windows default | Contents |
|---|---|---|---|
| `data` | `~/.local/share/warblekit` | `%LOCALAPPDATA%\Warblekit` | Model store, webview storage. |
| `cache` | `~/.cache/warblekit` | `%LOCALAPPDATA%\Warblekit\Cache` | Sources, renders, staging, tmp, yt-dlp cache, eviction journal. |
| `logs` | `~/.local/state/warblekit/log` | `%LOCALAPPDATA%\Warblekit\Logs` | App log and per-Job logs. |
| `models` | `<data>/models` | `<data>\models` | Downloaded weights and the install marker. |
| `config` | `~/.config/warblekit` | `%LOCALAPPDATA%\Warblekit` | `settings.json` (including the Restore record), `instance.lock`, NiceGUI storage secret. |
| `webview` | `<data>/webview` | `<data>\webview` | pywebview's persistent storage. |

`WARBLEKIT_HOME` replaces every root with one portable layout:
`data/`, `config/`, `cache/`, `logs/`, with models at `data/models` and webview storage
at `data/webview`. It is intended for portable installs, testing, and CI.

## 7.7 Release assets

A release is the exact asset set, not a superset: the three Linux files
(`tar.gz`, `tar.zst`, `AppImage`), the two Windows files (`portable.zip`, `setup.exe`),
`Warblekit-<ver>-src.tar.gz`, `Warblekit-<ver>-third-party-sources.tar.zst`, and
`SHA256SUMS`. `scripts/verify-release.sh` checks the archives, the Bundle-root licence
tree, the vendor lock, the exact names, the size budgets, and the sums. `SHA256SUMS` is
written last and covers every other asset.

The source archive is the tagged tree; the third-party archive contains the vendor and
copyleft package sources. Every Bundle also ships `LICENSE`, `THIRD_PARTY_NOTICES.md`,
`SOURCE_OFFER.md`, and `LICENSES/`; the generated tree is checked for drift by
`scripts/generate_notices.py --check`.

[Architecture index](../../ARCHITECTURE.md)
