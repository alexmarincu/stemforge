# FFmpeg and ffprobe

- Version: n9.1-55-g7b14643730
- Licence: GPL-3.0-or-later
- Copyright (c) 2000-2026 the FFmpeg developers
- Homepage: https://ffmpeg.org/
- Source: https://github.com/FFmpeg/FFmpeg/tree/7b14643730

FFmpeg and ffprobe are built by [FFmpeg-Builds](https://github.com/FFmpeg-Builds/FFmpeg-Builds)
as the GPL static variant, release `autobuild-2026-12-18-12-47`, version
`n9.1-55-g7b14643730`. The shipped `ffmpeg -buildconf` output is captured by
the release build into `LICENSES/ffmpeg/BUILDINFO.txt`. The pinned release
archives are mirrored in a project-controlled release asset, with the upstream
URLs recorded in `packaging/vendor.lock.json`, so upstream pruning does not
break a build.

The GPL build statically includes, among others, `libmp3lame` (LGPL-2.1),
`librubberband` (GPL-2.0-or-later), `libx264` and `libx265` (GPL-2.0-or-later),
`libsoxr` (LGPL-2.1), `libopus` and `libvorbis` (BSD-3-Clause), zlib, and
OpenSSL (Apache-2.0). The exact list and commits are recorded in
`LICENSES/ffmpeg/BUILDINFO.txt` and the release's third-party source bundle.
`ffplay`, the documentation, and the presets are not shipped.

## Licence texts

- [`GPL-3.0-or-later`](../common/GPL-3.0-or-later.txt)
