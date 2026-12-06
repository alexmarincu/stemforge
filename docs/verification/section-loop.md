# Section Loop: the native loop seam on WebKitGTK

This is the in-tree verification record for the Section Loop seam prototype in
[#175](https://github.com/alexmarincu/stemforge/issues/175) and the Section preview
amendment in [ADR-0023](../adr/0023-preview-renders-a-temporary-mix.md). It answers
three questions:

1. Does the app's one `<audio>` repeat a lossless Section-length file without an
   audible gap on WebKitGTK?
2. Does the answer change at a rendered Speed, or with the Mixer's Section preview
   source?
3. What is the exact WebView2 procedure and release-blocking gate?

The harness is not committed: it is a local probe home, a WebKit remote-inspector
driver, and `parec`/`pw-record` monitor captures. This record is the evidence, not a
benchmark suite.

## Host

| Item | Value |
| --- | --- |
| System | Archcraft rolling, Linux 7.3.5-arch1-1, x86_64 |
| Session | X11, bspwm, 3640x1920, unlocked |
| CPU / GPU | Intel Core i7-4800MQ, 8 threads / NVIDIA Quadro K610M, driver 470.256.02 |
| WebKitGTK | 2.54.4-1 (pywebview 6.2.1; GStreamer 1.28.9 base/good/bad/ugly) |
| Audio | PipeWire 1.6.12 packages; `pactl` reports the PulseAudio-compatible server on PipeWire 1.6.11 |
| Python | venv 3.14.6, NiceGUI 4.0.0; system 3.14.10 supplies `gi` |
| Tools | FFmpeg n9.1, Rubber Band 4.0.0, `parec` 17.0 (libpulse 17.0.0), `pw-record` 1.6.12 (libpipewire 1.6.12) |
| App code | commit `e2ccf93` on the Loop-seam branch; a fresh `STEMFORGE_HOME` |

The venv has no PyGObject. The probe gave it the system package locally, with no
repository change:

```sh
ln -s /usr/lib/python3.14/site-packages/gi .venv/lib/python3.14/site-packages/gi
```

## Files

All files are 44.1 kHz stereo. The tone completes an integer number of cycles in the
8-second files, so a sample-contiguous loop point is a clean continuation; any
exact-zero run in the sink is the player, not the source.

| File | Length | Codec | How it was made |
| --- | --- | --- | --- |
| `control-24.flac` | 24.000 s | FLAC 24-bit | 440/660 Hz continuous tone, no loop |
| `dry-100.flac` | 8.000 s | FLAC 24-bit | dry 100% source, 718 kbit/s |
| `dry-100.wav` | 8.000 s | float32 WAV | same source, format comparison |
| `mixer-100.flac` | 8.000 s | FLAC 24-bit | app `FfmpegTool.mix_stems`: 220 Hz Stem at 0 dB + 660 Hz Stem at -6 dB, 0 dB presentation gain |
| `mixer-100.wav` | 8.000 s | float32 WAV | the same mix, forced to the WAV fallback format |
| `rendered-110.flac` | 7.272721 s | FLAC 24-bit | app `RubberBandEngine.shift` at 110% Speed, then FLAC, 718 kbit/s |
| `mixer-110.flac` | 7.272721 s | FLAC 24-bit | app mix of two 110% rendered Stems |

The dry and Speed-rendered files were encoded with the app's lossless settings:

```sh
ffmpeg -f f32le -ar 44100 -ac 2 -i dry.raw -c:a pcm_f32le dry.wav
rubberband -3 -F --time 0.909090909 dry.wav rendered-110.wav
ffmpeg -i rendered-110.wav -ac 2 -ar 44100 -c:a flac -sample_fmt s32 \
  -bits_per_raw_sample 24 -compression_level 8 rendered-110.flac
```

The Mixer files came from the app's renderer, not an approximate command: the probe
called `FfmpegTool.mix_stems` with two `StemMixInput` rows and `presentation_gain_db=0`.
That is the code path `MixPreviewService` uses for the Mixer preview. A future Section
preview adds the start and end samples to the same render; this prototype has no
Section code to call, so the files are already Section-length.

## Procedure

### The one player and the media route

The app page has exactly one `<audio>` (`.sf-player audio`, `preload=none`,
`controls=false`). The probe confirmed `document.querySelectorAll('audio').length === 1`
on every run. Files were copied into the probe home's cache at
`$STEMFORGE_HOME/cache/loop/` and served by the existing cache-rooted route at
`http://127.0.0.1:8000/media/loop/<name>`. The route's byte-range support was checked:

```sh
curl -s -D - -o /dev/null -H 'Range: bytes=1000-1999' \
  http://127.0.0.1:8000/media/loop/dry-100.flac
# HTTP/1.1 206 Partial Content; content-range: bytes 1000-1999/717905
```

### Driving the one element

Create the 44.1 kHz float32 null sink first:

```sh
pactl load-module module-null-sink sink_name=sf_loop_175 rate=44100 channels=2 \
  sink_properties=device.description=SF_Loop_175
```

The app ran in its real native WebKitGTK window with the inspector server on port 9223
and its streams routed to that sink:

```sh
STEMFORGE_HOME=/tmp/opencode/sf-loop-175/home \
PULSE_SINK=sf_loop_175 \
WEBKIT_INSPECTOR_HTTP_SERVER=127.0.0.1:9223 \
.venv/bin/python -m stemforge
```

The driver connected to `ws://127.0.0.1:9223/socket/1/1/WebPage`, discovered the
`Target.targetCreated` page target, and sent `Runtime.evaluate` through
`Target.sendMessageToTarget`. The expression did only what the future Loop source swap
does:

```js
const a = document.querySelector('audio');
a.pause();
a.loop = true;
a.currentTime = 0;
a.src = '/media/loop/dry-100.flac';
a.load();
// listeners record; they never seek, start a second player, or watch the boundary
a.play();
```

The play call used the inspector's `emulateUserGesture: true` because a scripted
`play()` otherwise fails WebKitGTK's autoplay gate. This is the inspector equivalent
of the user's Play click. The expression also installed listeners for `play`, `playing`,
`pause`, `seeking`, `seeked`, `waiting`, `stalled`, `suspend`, `ended`, `error`,
`loadedmetadata`, `durationchange`, `canplay`, `canplaythrough`, `progress`,
`timeupdate`, and `ratechange`, a `MutationObserver` for `loop`/`src`/`preload`, and a
5 ms `currentTime` sampler. No client-side boundary watcher, Web Audio graph, second
audio element, or playback engine was added; the app code is unchanged.

### Capture and analysis

The controlled arm captured the null sink created before launch:

```sh
parec --device=sf_loop_175.monitor --format=float32le --rate=44100 --channels=2 \
  --raw capture.f32
```

`parec` started 0.5 s before `play()` and ran for 26 s, capturing two complete loop
boundaries; the event log also covered a third seek. The app's stream was verified on
the null sink with `pactl list sink-inputs`. Every page event carries
`performance.now()` and `currentTime`, and the driver stamps the host `time.time()` at
the recorder start, the play call, and the recorder stop. For the user-facing path, the
stream was moved to the analog sink
`alsa_output.pci-0000_00_1b.0.analog-stereo` (48 kHz s32le) and its monitor was captured
the same way; the stream volume was 15% for those runs, which changes amplitude but not
the presence of exact-zero samples.

The primary measure is the longest exact-zero run in the sink's PCM at each boundary:

```python
x = np.fromfile("capture.f32", dtype="<f4").reshape(-1, 2)
zero = np.abs(x).max(axis=1) == 0
# report runs >= 10 samples (0.23 ms), excluding the pre-play silence
```

The 24-second no-loop file, and the first cycle of every loop run, supplied the
control. The analysis also reports `currentTime` wraps, the
`seeking`/`waiting`/`seeked` sequence, and whether `ended` fires. A second
recorder, `pw-record` on the same monitor source, reproduced one full run as a check
against a `parec`-specific artefact.

## Results

### WebKitGTK null sink

Loop runs show a run of exact zeros at every loop boundary. The gap varies between
seams, runs, and files; every measured gap is recorded, not averaged.

| File | Speed | Loop runs | Exact-zero run per captured seam (ms) |
| --- | --- | --- | --- |
| `control-24.flac` | 100% | 1 (loop off) | none at 8.0 s or 16.0 s; only post-end silence |
| `dry-100.flac` | 100% | 5 | 62.06, 62.83 / 62.06, 62.22 / 19.41, 62.95 / 62.06, 62.74 / 19.39, 20.29 |
| `dry-100.wav` | 100% | 1 | 62.04, 62.04 |
| `mixer-100.flac` | 100% | 2 | 19.41, 20.61 / 19.41, 20.18 |
| `mixer-100.wav` | 100% | 1 | 62.04, 62.11 |
| `rendered-110.flac` | 110% | 1 | 21.34, 41.36, 16.64 |
| `mixer-110.flac` | 110% | 1 | 21.34, 41.36, 17.28 |

Every loop run logged `seeking`, `waiting`, and `seeked` at each boundary, with
`currentTime` wrapping to 0. `ended` never fired while `loop` was true. The first
`control-24` run had one `ended` at 24 s and no `seeking` at all. The null-sink gap
ranged from 16.64 ms to 62.95 ms.

The WAV/FLAC comparison is not a codec rule: the dry file measured about 62 ms in both
formats, while the same Mixer content measured 19–21 ms as FLAC and 62 ms as WAV. The
probe records both; the cause of that difference was not isolated.

### Two recorders on the same run

One `dry-100.flac` run was captured independently by `parec` and by `pw-record` on
`sf_loop_175.monitor`. Both saw the same two seams:

| Recorder | Seam 1 | Seam 2 |
| --- | --- | --- |
| `parec` | 19.39 ms | 20.29 ms |
| `pw-record` | 19.41 ms | 20.27 ms |

The agreement rules out a `parec`-only capture artefact for that run.

### WebKitGTK analog sink monitor

| File | Speed | Exact-zero run per captured seam (ms) |
| --- | --- | --- |
| `dry-100.flac` | 100% | 62.06, 79.61 |
| `mixer-100.flac` | 100% | 19.39, 80.00 |

The real analog path is not better than the null sink; it produced the longest gaps in
the matrix. The 19 ms first seam in the Mixer run is still a dropout.

### Event timeline at one seam

From the first `dry-100.flac` null-sink run, relative to the first `playing` event:

| Time | Event | Detail |
| --- | --- | --- |
| 8.039 s | `currentTime` sample | 8.000 → 0.000 |
| 8.041 s | `seeking` | `currentTime` 0, `readyState` 4 |
| 8.046 s | `waiting` | `readyState` 2, `networkState` 2 |
| 8.058 s | `seeked` | `currentTime` 0 |
| 8.059 s | `playing` | `currentTime` 0.0001, `readyState` 4 |
| 8.0–8.1 s | sink PCM | 62.06 ms of exact zeros, so `playing` was reported while the sink was still silent |

`timeupdate` fired about every 250 ms (109 events over the 24.5 s capture), so it
cannot resolve a seam of this length. The sink capture, not `timeupdate`, is the
evidence. The `loop` attribute was set before `load()`; the observer saw it change
from absent to `""`, and no `ended` event followed.

## Decision

**Defer Loop.** Native `loop` on this WebKitGTK host is not gapless. Every looped run
inserted a run of exact-zero PCM at every boundary; the smallest measured seam was
16.64 ms and the largest 80.00 ms. The no-loop 24-second control has no such runs at
the same times. A 16 ms hole is already audible on a sustained tone, and 60–80 ms is a
gross dropout; no second playback engine or client-side boundary watcher should be
added to paper over it. The objective result is enough to answer the ticket's question
even though no headphone listening test was performed.

Ship the Section row, in/out handles, time fields, Section-aware Play, and Section export.
With a Section set, Play is a one-shot start at In and stop at Out on the media clock; it
never seeks back, so it does not hide this seam (ADR 0026). Leave Loop deferred for
WebKitGTK; do not implement #177's Loop on this path. If the product wants
Loop only on Windows, the WebView2 gate below must pass first and the one-behaviour
decision needs an explicit re-scope. If a future WebKitGTK version changes the native
loop path, re-run this record rather than assuming the gap is fixed.

## Acceptance

| Criterion | Status |
| --- | --- |
| A harness plays a Section-length lossless file through the app's one audio element and repeats it with the native loop attribute. | Met. |
| WebKitGTK measurements cover a representative Section at 100% Speed and at least one rendered Speed, with the seam and gap recorded. | Met. |
| A WebView2 measurement is recorded on a real host, or an exact Windows procedure and a release-blocking gate are recorded when no host is available. | Met by the procedure and gate below; no Windows host was available. |
| The measurement is repeated with the Mixer's Section preview source. | **Partial — met with limitation.** The Mixer source was exercised through the real `FfmpegTool.mix_stems` renderer on already Section-length files, but not through a range-cut Section preview: no Section preview exists in this tree. |
| The verification note records the method, hardware, file format, results, and the ship-or-defer recommendation. | Met. |
| No client-side boundary watcher, Web Audio graph, or second audio element is added. | Met. |

## WebView2 release-blocking procedure

No Windows host was available here, so this is the exact procedure and gate for a
maintainer on Windows 10 22H2 or Windows 11 x64. It is release-blocking: the release
that claims Loop must not ship until it passes.

1. **Record the host.** Windows build, `StemForge.exe` version, WebView2 Evergreen
   Runtime version (`Get-AppxPackage *WebView2*` or the
   `HKLM\SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients` runtime entry), audio
   device, and driver. Use the same files and formats as the WebKitGTK matrix:
   `dry-100.flac`, `rendered-110.flac`, `mixer-100.flac`, and the WAV fallback
   `mixer-100.wav`. From source, run `uv sync` and use `uv run stemforge` in place of
   `.\StemForge.exe` below.
2. **Prepare the probe home.** In PowerShell:

   ```powershell
   $probeHome = "$env:TEMP\sf-loop-probe"
   New-Item -ItemType Directory -Force "$probeHome\cache\loop" | Out-Null
   Copy-Item -Path .\dry-100.flac, .\rendered-110.flac, .\mixer-100.flac, `
     .\mixer-100.wav -Destination "$probeHome\cache\loop\"
   $env:STEMFORGE_HOME = $probeHome
   $env:WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS = "--remote-debugging-port=9222"
   .\StemForge.exe
   ```

   If pywebview's own browser arguments override the variable, use the documented
   per-app policy value
   `HKCU\Software\Policies\Microsoft\Edge\WebView2\AdditionalBrowserArguments`, string
   name `StemForge.exe`, value `--remote-debugging-port=9222`, and remove it after the
   run.
3. **Verify the target.** `Invoke-RestMethod http://127.0.0.1:9222/json` lists the page
   at `http://127.0.0.1:8000/` with a `webSocketDebuggerUrl`. Connect directly with
   Chromium CDP (no WebKit `Target` wrapper) and confirm
   `document.querySelectorAll('audio').length === 1`.
4. **Drive the one element.** Send `Runtime.evaluate` with `userGesture: true` for the
   same expression used on WebKitGTK: pause, `loop = true`, set the `/media/loop/...`
   source, `load()`, listeners, `play()`. Do not seek on `ended` and do not add a
   second element.
5. **Capture the device.** Record 25–30 s around three loops with Audacity:
   Host **Windows WASAPI**, Recording device the active speakers/headphones
   **loopback**, 2 channels at the device rate, 32-bit float. Export WAV;
   `ffmpeg -f dshow -i audio="<loopback device>"` is an alternative where that device
   exists. Record the capture rate and convert to raw float32 for the same analyser.
6. **Pass/fail.** Run the dry 100% file, the rendered 110% file, the Mixer source, and
   the WAV fallback. The gate fails if any boundary has an exact-zero run longer than
   1 ms (44 samples at 44.1 kHz), any repeated or dropped samples, or an audible
   click/dropout in a headphone check. A pass on WebView2 alone does not make
   WebKitGTK Loop gapless; it only supports an explicit Windows-only re-scope.

## Limits

- One Linux host, WebKitGTK 2.54.4, GStreamer 1.28.9, PipeWire. Other WebKitGTK
  versions, sinks, Wayland, and Windows were not measured.
- The null sink is the best case; the analog monitor is closer to what a user hears but
  is still pre-DAC. The real-sink run used 15% stream volume to keep the probe quiet;
  exact-zero runs are volume-independent, but no acoustic or headphone test was done.
- The app was driven through the remote inspector, not a pointer click. That is the
  same element and pipeline, but `emulateUserGesture` is not a literal gesture.
- Loop does not exist in this tree. The harness replaces the element's source, which
  exercises the same one `<audio>`, `/media` route, and lossless formats that #177 will
  use; it does not exercise the future Section preview lifecycle. The Mixer arm used
  the renderer and format the Mixer already uses, not a start/end cut.
- The gap is not a single number: it varied from 16.64 ms to 80.00 ms across seams and
  runs. That variation is part of the result. The cause was not isolated; the control
  and the two-recorder check show it is the sink's PCM, not the analyser.
- The WAV/FLAC comparison was not consistent across content. It is recorded as measured,
  not as a codec conclusion.
- The app's own `timeupdate` and NiceGUI timers were running during the probe. They do
  not seek; the only new listeners recorded events.
