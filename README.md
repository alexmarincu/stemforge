<p align="center">
  <img src="src/stemforge/assets/stemforge-512.png" width="128" height="128" alt="StemForge icon: four dark waveform bars on an orange circle">
</p>

<h1 align="center">StemForge</h1>

<p align="center">
  <b>Local stem separation, a per-Stem Mixer, Sections, Pitch and Speed, and export.</b><br>
  Take a song apart on your own machine: four or six stems, an Instrumental, a
  per-Stem Mixer, Sections, and Render sets at any Pitch and Speed, with no account
  and no upload.
</p>

<p align="center">
  <img alt="Linux · Windows" src="https://img.shields.io/badge/Linux%20%C2%B7%20Windows-26282e?style=flat-square">
  <img alt="Licence: GPL-3.0-only" src="https://img.shields.io/badge/licence-GPL--3.0--only-3a3a3a?style=flat-square">
  <img alt="Python 3.14" src="https://img.shields.io/badge/python-3.14-3776ab?style=flat-square&logo=python&logoColor=white">
  <img alt="Status: beta" src="https://img.shields.io/badge/status-beta-d69e2e?style=flat-square">
</p>

<p align="center">
  <a href="https://github.com/alexmarincu/stemforge/releases/latest"><b>Download StemForge</b></a> ·
  <a href="#what-it-does">What it does</a> ·
  <a href="#screenshots">Screenshots</a> ·
  <a href="#download">Download</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#build-from-source">Build from source</a> ·
  <a href="#contributing">Contributing</a>
</p>

## What it does

StemForge is a desktop app for taking a song apart. Import an audio file — or a YouTube
link — and StemForge separates the Track into four or six Stems, depending on the
Separation model: vocals, drums, bass, and other, plus guitar and piano with Six stems.
Vocals and Instrumental are the two primary outputs.

From there you can shift Pitch by up to twelve semitones and set Speed from 50% to 150%:
Pitch keeps the duration, Speed keeps the pitch and formants, and one Render captures
both in one Rubber Band pass. Preview every version on the transport's Waveform strip
with its Playhead and Section handles. Set a Section's in and out points, play it once
from In to Out, and export the span. Balance the Stems with the Mixer's gain, Mute, and
Solo, A/B the 100% Speed sets against the Original, and export WAV, FLAC, or MP3 — one
output, every output in a Batch export, a Section, or a Mixdown under the frozen Mixer
state — with optional Peak normalize and one Export filename template.

At launch with an empty Workspace, Restore offers the Tracks most recently open from the
cache with each selected Output version. Keyboard shortcuts cover Space and seek, A/B,
the visible Outputs, Mute and Solo on the Selected Stem, and `?` for the Keyboard
shortcuts dialog.

Everything runs on your machine. There is no account and no telemetry, and your audio
is never uploaded. StemForge uses the network only to download a separation model's
pinned weights after you accept the model notice — or to fetch the single YouTube video
you ask for. YouTube import is consent-gated and can be turned off in Settings, and
Settings → Separation models downloads or removes each model's weights.

## Screenshots

<p align="center">
  <img src="docs/screenshots/workspace.png" width="900" alt="The StemForge Workspace at v0.4.0 with the demo Track after a Separation: the transport's Waveform strip and Section row sit above the Mixer card's four Stem rows at 0.0 dB, the Pitch &amp; Speed card is at 100%, and Outputs lists the Original, Vocals, and Instrumental.">
</p>
<p align="center">
  <sub>The Workspace after a Separation: the Waveform strip fills the transport above its Section row, the Mixer card lists the four Stems at neutral gain, the Pitch &amp; Speed card sits at 100%, and the primary outputs come first.</sub>
</p>

<p align="center">
  <img src="docs/screenshots/pitch.png" width="900" alt="The Pitch &amp; Speed card set to plus 3 semitones and 90% Speed, the +3 · 90% version selected in Outputs with the rendered Vocals and Instrumental listed at 0:22, and the transport's Waveform strip above.">
</p>
<p align="center">
  <sub>A +3 semitone / 90% Speed Render, with the +3 · 90% version active; the Waveform strip shows that version's structure and Outputs marks it level-adjusted −2.9 dB. A/B needs a Render set at 100% Speed, so neither side is lit here.</sub>
</p>

<p align="center">
  <img src="docs/screenshots/mixer.png" width="900" alt="The Mixer on the +3 · 90% Render: the Mixer toggle is active, now-playing reads Mixer · +3 · 90%, Vocals is soloed in amber at +3.0 dB, Drums sits at −2.0 dB, Bass at +1.5 dB, Other at 0.0 dB, and the Waveform strip is dimmed for the Mixer source.">
</p>
<p align="center">
  <sub>The Mixer on the +3 · 90% Render: solo Vocals and shape Drums and Bass with per-Stem Mixer gain. The Waveform strip dims because the temporary mix has no envelope of its own. The Mixer is session-only and per Track; it shapes Preview and a Mixdown and never rewrites an Artifact.</sub><br>
  <sub>Screenshots use a synthesised demo track.</sub>
</p>

## Features

<table>
  <tr>
    <td width="33%" valign="top">
      <h3>Four or six stems, two headline outputs</h3>
      Standard and Fine-tuned produce vocals, drums, bass, and other; Six stems adds
      guitar and piano. Vocals and Instrumental are presented first; the remaining
      Stems are one click away.
    </td>
    <td width="33%" valign="top">
      <h3>Pitch &amp; Speed</h3>
      Shift a Track or all of its Stems by ±12 semitones and set Speed from 50–150%
      in 1% steps, with presets. One Render captures one Pitch and Speed pair;
      Pitch keeps the duration, Speed keeps the pitch and formants. A/B compares
      only at 100% Speed.
    </td>
    <td width="33%" valign="top">
      <h3>Listen and shape</h3>
      Preview any Artifact, set per-Stem Mixer gain, Mute, or Solo, A/B against the
      Original or the newest Render at 100% Speed, and export a single output, a
      Batch export, a Section, or a Mixdown through a native save dialog.
    </td>
  </tr>
  <tr>
    <td width="33%" valign="top">
      <h3>Waveform and Sections</h3>
      The Waveform strip draws each Artifact's peak envelope with a Playhead and
      Section handles. Set in and out points on one Output version, play once from
      In to Out, and export the span. Loop is deferred.
    </td>
    <td width="33%" valign="top">
      <h3>Export filename template and Peak normalize</h3>
      One Settings template with <code>{track}</code>, <code>{output}</code>,
      <code>{version}</code>, <code>{pitch}</code>, <code>{speed}</code>, and
      <code>{section}</code> tokens names every Export except Save original.
      Optional Peak normalize scales the written copy to −1 dBFS sample peak; a
      Batch export shares one gain.
    </td>
    <td width="33%" valign="top">
      <h3>Restore and Keyboard shortcuts</h3>
      At launch, Restore offers the Tracks most recently open from the cache with
      their selected Output versions. Keyboard shortcuts cover transport, A/B,
      Outputs, Mute and Solo, and <code>?</code>; Settings → Behaviour turns them
      off.
    </td>
  </tr>
  <tr>
    <td width="33%" valign="top">
      <h3>Your files, or a link</h3>
      Import WAV, MP3, FLAC, or M4A by drag-and-drop. YouTube import is
      consent-gated, accepts one public video at a time, and can be turned off in
      Settings.
    </td>
    <td width="33%" valign="top">
      <h3>Offline by design</h3>
      No account, no telemetry, no upload. The only network use is a model
      weight download and an import you explicitly ask for.
    </td>
    <td width="33%" valign="top">
      <h3>Jobs you can see and stop</h3>
      Every Import, Separation, Render, Mixdown, and Export reports progress and
      can be cancelled. Recent files, Restore, and the cache are managed in
      Settings.
    </td>
  </tr>
</table>

## Good to know

- **The Separation models are separate downloads with no granted licence.** StemForge
  bundles the app, not the weights. Standard (`htdemucs`) downloads about 84 MB,
  Fine-tuned (`htdemucs_ft`) about 336 MB, and Six stems (`htdemucs_6s`) about 55 MB
  after a separate notice. Settings → Separation models lists each model's installed
  state and sizes, downloads absent weights through the install Job, and removes
  installed weights; removal is refused while a Job is queued or running and never
  deletes committed Stems or Separations. The Demucs author says the weights' licence is
  not clear and likely non-commercial, because the training data included research-only
  MusDB material.
- **YouTube import is deliberately narrow.** One public, non-age-gated video per
  import, with no playlists, channels, accounts, or cookies. You confirm you have the
  right to use the content before anything is fetched.
- **A Separation is capped at 30 minutes** of local audio, or 15 minutes for a YouTube
  import. Longer Tracks are refused after probing rather than processed slowly.
- **It runs on the CPU.** A long track takes minutes, not seconds, and progress and
  cancellation stay available throughout.
- **The Workspace is a session, not a project library.** Tracks and their Artifacts
  live in a cache that survives restarts. On launch with an empty Workspace, Restore
  offers the Tracks most recently open (up to 50, newest first) and reopens them from
  committed cache manifests with each selected Output version. Restore stores no audio,
  names, folders, tags, search, or Mixer state, and clearing it never deletes cached
  audio.
- **Mixer state, Sections, and the Selected Stem are session-only.** Mixer gain, Mute,
  and Solo are per Track and reset when the app closes; they shape Preview and a
  Mixdown only and never rewrite an Artifact or the Artifact set's presentation gain.
  A Section belongs to one Output version and clears when the version changes; Play
  stops once at Out, and Loop is deferred.
- **Peak normalize targets sample peak, not loudness.** It scales only the copy an
  Export writes so its loudest sample reaches −1 dBFS; true-peak metering, LUFS, and a
  limiter are absent, and MP3 can decode slightly above the target.
- **Accessibility is part of the shell.** Controls expose names, roles, and states;
  focus order follows the layout; dialogs trap focus; Job state changes are announced;
  reduced motion is honoured; and shipped text clears WCAG AA contrast. Two follow-ups
  remain tracked: Linux speech gaps with WebKitGTK 2.54.4 and Orca 51.2 (#226) and
  focus retention across some re-renders and dialog closes (#225).
- **On Linux, Preview needs the GStreamer stack.** Without it StemForge still separates
  and exports, announces the degraded mode in the app, and never fails silently.

## Download

Get the latest build from the [releases page](https://github.com/alexmarincu/stemforge/releases/latest).
Every release includes a `SHA256SUMS` file to check the downloads against. `<ver>` is
the version number from the release tag.

> [!NOTE]
> StemForge is in beta: expect rough edges. `Settings` → `Support` → `Copy diagnostics`
> produces a report you can paste into an issue (it contains local file paths, so
> review it first).

All builds are 64-bit and need a 4-core AVX2 x86-64 CPU, 8 GB of RAM, and 20 GB of
free disk; 16 GB and an SSD are recommended.

**Windows** (10 22H2 or newer, 11)

| File | What it is |
|---|---|
| `StemForge-<ver>-win64-setup.exe` | Installer for most PCs: per-user, no administrator rights. |
| `StemForge-<ver>-win64-portable.zip` | No install: unzip and run `StemForge.exe`. |

StemForge needs Microsoft Edge WebView2, present on current Windows 10 and 11. The
portable ZIP includes the offline bootstrapper. The build is unsigned, so SmartScreen
may warn; check the file against `SHA256SUMS` before choosing **Run anyway**.

**Linux** (x86-64; glibc 2.35 or newer, for example Ubuntu 22.04+, Debian 12+, Fedora
current, Arch current)

| File | What it is |
|---|---|
| `StemForge-<ver>-linux-x86_64.tar.gz` | Portable Bundle: the primary artifact. Extract and run `./run.sh`. |
| `StemForge-<ver>-linux-x86_64.tar.zst` | The same tree, zstd-compressed. |
| `StemForge-<ver>-linux-x86_64.AppImage` | Thin single-file wrapper around the same Bundle. Needs FUSE 2, or run it with `--appimage-extract-and-run`. |

The native window needs host GTK 3, WebKitGTK 4.1 (2.44 or newer), Soup 3, GStreamer,
and a GCC 11+ C++ runtime; StemForge does not bundle them. Without the window stack,
`run.sh` starts the same app in browser mode and prints the URL. The
[Linux packaging notes](packaging/linux/README.md) list the packages and the WebKitGTK
workaround for some NVIDIA drivers.

The first Separation downloads that model's pinned weights after a model notice; they
are not GPL-licensed (see [Good to know](#good-to-know)). To fetch them in advance, run
`./run.sh --install-model --accept-model-licence` on Linux or
`StemForge.exe --install-model --accept-model-licence` on Windows.

Each release also ships `StemForge-<ver>-src.tar.gz` and the third-party
corresponding-source archive; see [Licence and source](#licence-and-source).

## How it works

StemForge is a Python application: NiceGUI for the interface, pywebview for the native
window, Demucs for Separation, Rubber Band for Pitch and Speed, and FFmpeg for decoding,
export, and the temporary Mixer mix. Separation runs in a separate worker process, and
one queue serialises every Job so the window stays responsive.

1. **Import** decodes a Source once into a canonical stereo 44.1 kHz float32 WAV in
   the cache. The native file is kept untouched.
2. **Separation** sends overlapping 8-minute blocks to the chosen model in the worker,
   crossfades the overlaps, writes its four or six Stems plus the Instrumental, and
   records one peak-envelope Waveform sidecar per output.
3. **Render** applies one Pitch and Speed pair to the original Track or all of its
   Stems in one Rubber Band pass: Pitch keeps the duration, Speed keeps the pitch and
   formants, and the original is never modified. One pair makes one Render set and one
   Output version.
4. **Export** copies an Artifact, or derives a copy at export time, to a location you
   choose through a native save dialog: a single output, a Batch export, a Section, or
   a Mixdown, with optional Peak normalize and the Export filename template. Derived
   copies are never cached, and an Export never overwrites the source audio or an
   existing file.

The Mixer shapes Preview and a Mixdown without touching that pipeline: per-Stem gain,
Mute, and Solo are summed into a temporary lossless file for Preview, and a Mixdown
stages its own mix inside the Export Job. The Waveform strip draws the manifest-listed
peak envelopes, and Restore rebuilds Tracks from committed cache manifests.

The [architecture decision records](docs/adr/) explain why the pipeline looks like
this, from the canonical audio format to the one-worker job queue.

## Build from source

Requires [uv](https://docs.astral.sh/uv/) and Python 3.14. The full local gate
also requires [ShellCheck](https://www.shellcheck.net/),
[PowerShell 7](https://github.com/PowerShell/PowerShell) (`pwsh`), and
[Node.js](https://nodejs.org/) or [Deno](https://deno.com/); install them with
your package manager or their official installer. `scripts/check.sh --fast`
needs only uv and Python.

```sh
git clone https://github.com/alexmarincu/stemforge
cd stemforge
git config core.hooksPath .githooks
uv sync
uv run stemforge
scripts/check.sh
```

That command installs the pre-commit and pre-push hooks: a commit runs the fast
checks and a push that updates a ref runs the full gate. Bypass either with
`--no-verify`.
`scripts/check.sh --fast` skips the tests and the full-environment checks.

On Linux, the native window needs GTK 3, WebKitGTK 4.1, and GStreamer installed
system-wide, plus the matching Python bindings in the venv:

```sh
uv pip install pygobject pycairo
```

`scripts/check.sh` syncs with `--inexact`, so it will not remove those bindings.
Without the native stack, `STEMFORGE_BROWSER=1 uv run stemforge` serves the UI at
`http://127.0.0.1:8080`.

`scripts/check.sh` runs the checks CI can make on one machine: the lockfile,
formatting, lint, strict typing, the import contracts, ShellCheck and the
PowerShell parser, the notice and licensing checks, the unit, UI, and licensing
tests in CI's marker split plus a small mixed-marker smoke check, followed by a
self-test of the installed app. The full gate fails when ShellCheck, a usable
PowerShell 7, or Node.js/Deno is missing instead of skipping those checks.
Integration tests run when `ffmpeg` and `ffprobe` are available; the slow tests
exercise torch and Demucs. Bundle and installer builds live in
[`packaging/`](packaging/), with per-platform instructions for
[Linux](packaging/linux/README.md) and
[Windows](packaging/windows/README.txt).

## Project and docs

| Path | What it covers |
|---|---|
| [`ARCHITECTURE.md`](ARCHITECTURE.md) | Entry index to the chapter pages under [`docs/architecture/`](docs/architecture/) covering packages, Jobs, the worker boundary, deployment, and crosscutting rules. |
| [`GLOSSARY.md`](GLOSSARY.md) | The shared vocabulary: Track, Stem, Instrumental, Separation, Separation model, Mixer, Pitch shift, Speed, Waveform, Section, Mixdown, Render, Render set, Artifact, Export. |
| [`DESIGN.md`](DESIGN.md) | The app shell's visual language entry point, linking the chapter and component-pattern pages under [`docs/design/`](docs/design/): palette, typography, component patterns, layout, and the agent checklist. |
| [`docs/adr/`](docs/adr/) | Accepted architecture decisions and their consequences. |
| [`scripts/check.sh`](scripts/check.sh) | The local CI gate. |
| [`packaging/linux/README.md`](packaging/linux/README.md) and [`packaging/windows/README.txt`](packaging/windows/README.txt) | Frozen Bundle, AppImage, and Windows installer builds. |
| [`docs/agents/`](docs/agents/) | Repository conventions for contributors and coding agents. |

## Contributing

StemForge is in beta, so small, focused fixes are the easiest to review. Bug reports
and feature requests go to [GitHub Issues](https://github.com/alexmarincu/stemforge/issues).
Include your operating system, the StemForge version, and a diagnostics report
(`Settings` → `Support` → `Copy diagnostics`).

Before opening a pull request, run `scripts/check.sh`; it runs everything CI can
check on one machine.

## Licence and source

StemForge is licensed under the GNU General Public License, version 3 only
(`GPL-3.0-only`); see [`LICENSE`](LICENSE).

Every release ships its Corresponding Source and a third-party source archive;
[`SOURCE_OFFER.md`](SOURCE_OFFER.md) explains how to get or request them in writing.
[`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md) lists bundled components, versions,
licences, and sources. The vendored FFmpeg, ffprobe, Rubber Band, and Deno keep their
own licences. The Separation model weights are not part of the Bundle or its licence;
their notice is shown before the download.
