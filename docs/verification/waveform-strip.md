# Waveform strip: generation, repaint, and the Playhead

This is the in-tree verification record for the Waveform strip in
[#137](https://github.com/alexmarincu/stemforge/issues/137) and
[ADR-0024](../adr/0024-waveform-envelopes-are-derived-sidecars.md). It answers three
questions:

1. Does one-pass envelope generation fit the import budget?
2. Does the strip regress page-wide repaint against `main`?
3. Is the Playhead smooth without a `requestAnimationFrame` loop?

The measurement harnesses are not committed: they are local scripts that drive the
real window or a browser, and this record is the evidence, not a benchmark suite.

## Host

| Item | Value |
| --- | --- |
| System | Archcraft rolling, Linux 7.3.5, x86_64 |
| CPU | Intel Core i7-4800MQ, 8 threads |
| Session | X11, bspwm with picom, 3640x1920 across two monitors |
| WebKitGTK | 2.54.4 |
| Chromium | Brave 158.1.100.62 |
| FFmpeg | system n9.1 |
| Python | 3.14.10 |

## Procedure

### Generation

Two synthetic float32 stereo 44.1 kHz masters of ten and thirty minutes. For each, the
removed peak-only command (`ffmpeg … -af astats -f null -`) and the shipped
`MediaTool.measure_waveform` ran three times, alternating, and the median is reported.
The six-output case is six sequential measurements of the ten-minute master. The sidecar
is the exact document `write_waveform_sidecar` writes for each master.

### Page-wide repaint

`scripts/measure_window_rendering.py --condition default --size 1280x820 --size
3640x1920 --tracks 1 --seconds 4 --scroll-events 120`, run three times on `main`
(`027f244`) and three times on the integration tip, alternating arms. The harness opens
the native WebKitGTK window, imports one one-second tone through the app's own dialog,
samples idle CPU, then scrolls the rail and resizes the window. Values are percent of one
CPU core and the table reports the median of the three cells. The app and the renderer
are sampled separately; the bar is about the renderer.

### Playhead and memory

Browser mode (`STEMFORGE_BROWSER=1`) at `http://127.0.0.1:8080`, a 20-second synthesised
track seeded through `--import` and opened from Recent, at a 1280x820 viewport. The page
was instrumented through the browser tools: `timeupdate` and `transitionrun` were counted
for five seconds and the strip's `--sf-waveform-progress` value was read at 16 ms intervals. The
page heap, DOM node count, canvas count, and the size of the peaks payload were read from
the same page.

## Results

### Generation

| Case | Peak-only pass | One-pass envelope | Added | Bar |
| --- | --- | --- | --- | --- |
| 10-minute master | 1.000 s | 1.302 s | +0.302 s | — |
| 30-minute master | 3.095 s | 3.193 s | +0.098 s | ≤ +2 s — pass |
| Six 10-minute outputs | 6.643 s | 8.030 s | +1.387 s | ≤ +5 s — pass |

The envelope replaces the peak-only decode rather than adding a second one; the added
cost is the per-window `astats`/`ametadata` work. Both passes report `-21.07 dBFS` on the
tone and the envelope carries exactly 1,000 buckets at both durations.

| Sidecar | Bytes | Bar |
| --- | --- | --- |
| 10-minute master | 7,064 | ≤ 10 KB — pass |
| 30-minute master | 7,065 | ≤ 10 KB — pass |

Peak RSS of the thirty-minute FFmpeg process was 49.1 MiB for the peak-only pass and
51.3 MiB for the envelope, two runs each: +2.2 MiB (+4.4%).

### Page-wide repaint

| Size | Arm | Idle app | Idle renderer | Scroll app | Scroll renderer | Resize renderer |
| --- | --- | --- | --- | --- | --- | --- |
| 1280x820 | `main` | 0.2 | 0.0 | 0.0 | 6.0 | 61.6 |
| 1280x820 | Waveform | 0.5 | 0.0 | 1.0 | 6.0 | 61.7 |
| 3640x1920 | `main` | 0.2 | 0.0 | 0.0 | 8.0 | 38.4 |
| 3640x1920 | Waveform | 0.5 | 0.0 | 0.0 | 7.1 | 36.2 |

Against `main` at the same window size: resize renderer +0.2% at 1280x820 and −5.7% at
3640x1920; scroll renderer 0% and −11.3%; idle renderer 0.0 in both arms. Bar: ≤ 10%
regression — pass. The app process moved from 0.2 to 0.5 at idle and from 0.0 to 1.0 while
scrolling at 1280x820; both are under 1% of one core, which is inside the run-to-run spread
the limits below record. The renderer is the painting measure because it owns the canvas
bitmaps; the app deltas are sub-1%-of-a-core noise, not a regression trend.

The first attempt drew the envelope as an inline SVG path. Its median resize renderer was
69.7 at 1280x820 (+13.1% versus `main`) and 41.5 at 3640x1920 (+8.1%). Deduplicating the
played and unplayed silhouettes through one `<use>` did not change it (70.0 and 42.3), and
a placeholder-only strip with no path measured 60.6 and 35.0. The cost was therefore the
thousand-point path itself, not the strip's height or paint count, so the drawing layer
moved to canvas. The table above is the shipped canvas.

### Playhead

Five seconds of playback produced 18 `timeupdate` events with gaps between 259 and 272 ms
(median 266 ms, about 3.8 updates a second). Every update started a
`transitionrun` on the Playhead; its computed transition duration is 0.26 s. At 1280x820
the strip is 839 px wide for the 20-second Track, so one update advances the Playhead about
11.2 px, and the CSS transition glides that step over 260 ms. That leaves about 6 ms of
standstill between updates, against 146 ms with the earlier 120 ms transition, so the
marker moves continuously without a per-frame loop. The source contains no
`requestAnimationFrame`.

Judged against the no-loop design, the Playhead passes: it never teleports and never moves
backwards, and the transition bridges each media update. It is not a 60 fps animation; the
cadence is the media element's, not the page's. Pausing lets the last transition finish in
under 260 ms and then the marker holds. A user seek runs the same 260 ms transition, which
reads as a short catch-up rather than lag because the native range thumb moves immediately;
a version switch replaces the transport and paints the new server position without carrying
the old marker over.

### Memory

At 1280x820 the page held 364 DOM nodes and two waveform canvases, with a 13.7 MiB JS heap
and a 6,848-character (about 6.7 KB) peaks payload on the strip. That is the whole page's
heap, not an increment measured against `main`, so it is context rather than a bar.

## Decision

The strip ships on two canvases: an unplayed base and a clipped played overlay, both
painted once per transport update and again when their strip settles to a new size. The
drawing is sized from the strip's laid-out `clientWidth` and `clientHeight`, and one
`ResizeObserver` per strip replaces the old `1000`-pixel fallback and window resize timer;
the page-wide draw script returns early if it has already run, so a second page build does
not stack observers. The sidecar schema and the application seam that resolves it are
unchanged. The seek control is a raw native range input rather than the earlier styled
Quasar slider, so click, drag, arrow keys, Home/End, and focus stay the browser's. The
peak-only measurement is gone; the YouTube import and repair path was its last caller, and
it now reads its gain from the same one-pass envelope and commits the source sidecar like a
file import does.

## Limits

- One Linux host, a warm page cache, and synthetic sine masters. These are wall times, not
  guarantees; a cold cache or a different codec moves the generation numbers.
- The repaint harness samples whole processes over a few seconds. Run-to-run spread is
  several points of one core, so the 1280x820 delta sits at the noise floor; the medians
  of three alternating runs are the evidence, not a single cell.
- Repaint was measured in the native WebKitGTK window. The Playhead was measured in
  Chromium because the native window has no JavaScript instrumentation. Both engines are
  supported; neither is the other.
- The automated Chromium window was treated as occluded for animation and screencast
  purposes: `requestAnimationFrame` produced 6 frames in 5 seconds and the CDP screencast
  achieved 16.5 fps, so frame-rate continuity could not be measured directly. The
  `timeupdate` cadence and the transition count are the reliable evidence.
- The Playhead judgement is at 1280x820, but the cadence is media-clock driven; a different
  viewport changes the pixel step, not the update rate. The 260 ms transition is chosen from
  the measured 266 ms median, so the 6 ms hold is arithmetic from those medians rather than a
  separate frame measurement; a host with a slower `timeupdate` cadence would hold longer.
- Sidecar size depends on the peaks' decimal content; these masters are varied and land at
  about 7 KB, matching ADR-0024's "about 7 KB" rather than the earlier 4 KB tone.
- The page heap figure is Chromium's whole-page heap after loading one Track, not a leak
  test and not an increment against `main`.
