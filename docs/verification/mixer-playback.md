# Mixer playback: the browser graph and the temporary mix

This is the in-tree verification record for the Mixer playback decision in
[ADR-0023](../adr/0023-preview-renders-a-temporary-mix.md). It answers three questions:

1. Can WebKitGTK and Chromium play five Stems through Web Audio in sync, and can
   they seek them in sync?
2. Which preview formats can the WebView play?
3. What does an FFmpeg temporary mix cost?

The probe harness is not committed: it is a local HTML page served from a
temporary directory, driven by MiniBrowser for WebKitGTK and by Brave through the
browser extension for Chromium. This record is the evidence, not a benchmark
suite.

## Host

| Item | Value |
| --- | --- |
| System | Archcraft rolling, Linux x86_64 |
| Session | X11, bspwm |
| Screen | 3640x1920 across two monitors |
| WebKitGTK | 2.54.4 (MiniBrowser, `webkit2gtk-4.1`) |
| Chromium | Brave 158, `Chrome/158.0.0.0` |
| Python | 3.14.10 (system `python3` for the MiniBrowser harness) |
| Audio | PipeWire 1.6.11 with the PulseAudio compatibility server; a `module-null-sink` named `probe` for the non-audible runs |
| FFmpeg | system n9.1 and the bundled `n9.0.2` build |

## Procedure

### Browser graph

Five 10-second stereo 44.1 kHz MP3s at 192 kbit/s, each a different sine
frequency. The page creates five `Audio` elements, routes each through
`createMediaElementSource` and a `GainNode` at 0.01 into the destination, and
attaches one `AnalyserNode` to the sum. The page reports from element zero's
`timeupdate`, so the sample clock is the media pipeline rather than a JavaScript
timer.

Two runs per engine:

- **Start together.** Set `currentTime` to 0 on all five, call `play()` inside
  `Promise.all`, and sample `currentTime` for every element at 2.5 s, 5.0 s, and
  8.0 s.
- **Seek.** At 2.5 s, set `currentTime` to 5.0 on all five at once and sample
  again after the seek.

Chromium ran in a Brave tab and was clicked through the browser extension.
WebKitGTK ran in a 400x240 MiniBrowser window on the unlocked host and was
clicked through `xdotool`. The audio graph itself was also checked with one
element and no seek, on both engines.

### Formats

The same page loaded MP3, 16-bit WAV, float32 WAV, and FLAC files and waited for
`loadedmetadata`.

### Temporary mix

Four 4-minute and four 30-minute float32 stereo WAV sine stems. One FFmpeg
command per output:

```sh
ffmpeg -i s0.wav -i s1.wav -i s2.wav -i s3.wav \
  -filter_complex "[0:a]volume=0dB[a0];[1:a]volume=-6dB[a1];[2:a]volume=-3dB[a2];[3:a]volume=3dB[a3];[a0][a1][a2][a3]amix=inputs=4:normalize=0[out]" \
  -map "[out]" -c:a <codec> mix.<ext>
```

Codecs: `pcm_s16le`, `pcm_f32le`, `flac`, and `libmp3lame` at 192 kbit/s. Times
are wall time on the host above, not a guarantee.

## Results

### Five-element sync

| Engine | 2.5 s | 5.0 s | 8.0 s | Seek all to 5 s |
| --- | --- | --- | --- | --- |
| Chromium | 11.6 ms | 8.7 ms | 11.6 ms | all five at 6.902132 s |
| WebKitGTK | 130.6 ms | 104.5 ms | 104.5 ms | stalled; no post-seek sample |

The WebKitGTK spread settles at ~105 ms and does not grow between 5 s and 8 s,
which is evidence of a fixed start offset rather than accumulating drift. The
first sample at 2.5 s is still converging. A one-element graph played on both
engines and the analyser saw non-zero output.

### Formats

| Format | WebKitGTK `loadedmetadata` |
| --- | --- |
| MP3 192 kbit/s | yes, 10.031 s |
| 16-bit WAV | yes, 10.000 s |
| float32 WAV | yes, 10.000 s |
| FLAC | yes, 10.000 s |

### Temporary mix

| Duration | 16-bit WAV | float32 WAV | FLAC | MP3 192 kbit/s |
| --- | --- | --- | --- | --- |
| 4 min | 0.34 s | 0.27 s | 0.41 s | 2.5 s |
| 30 min | 1.65 s | not measured | about 3 s (4-minute rate x 7.5) | 19.5 s |

## Decision

The browser graph is acceptable on Chromium at about 10 ms and not acceptable on
WebKitGTK at about 105 ms plus a multi-element seek stall. The Mixer uses a
server-rendered temporary mix played by the existing single `<audio>`; see
[ADR-0023](../adr/0023-preview-renders-a-temporary-mix.md).

## Limits

- The sync run lasted 8 seconds, not four minutes. It measures start skew and
  short-term stability, not long-term drift. The flat 5 s and 8 s figures are
  evidence against accumulating drift, not proof.
- One Linux host was measured. No Windows WebView2 runtime was tested; Chromium
  is the same engine family, not the runtime.
- MiniBrowser is WebKitGTK, not pywebview. The app uses the same library, but the
  harness is not the app.
- The five-element WebKitGTK run used the null sink; the single-element control
  played on the real sink. The null sink may change pipeline startup timing.
- The seek test set `currentTime` on all five at once. A sync controller could
  seek one element at a time; the stall is a warning, not a proof that no
  correction is possible.
- No listening test was performed. The figures are `currentTime` spreads, not
  measured acoustic delays.
- The probe harness lives outside the repository; this record describes it, not
  ships it.
