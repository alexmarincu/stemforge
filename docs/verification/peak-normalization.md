# Peak normalize: sample peak, double gain, MP3 overshoot, Sections, batch balance, and silence

This is the in-tree verification record for the Peak normalize choice in
[#140](https://github.com/alexmarincu/stemforge/issues/140), decided in
[ADR-0002](../adr/0002-static-safety-gain.md) and
[ADR-0025](../adr/0025-export-may-derive-a-copy-at-export-time.md), described in
[ARCHITECTURE.md](../../ARCHITECTURE.md) section 6.7 and [DESIGN.md](../../DESIGN.md) under
**Toasts and dialogs**, and named in [`GLOSSARY.md`](../../GLOSSARY.md) under
**Peak normalize**. It answers six questions about the shipped code:

1. Does the −1 dBFS target mean sample peak or true peak, and how far apart are they on
   inter-sample material?
2. Does a hot Artifact set whose Presentation gain has already engaged get its
   Presentation gain applied twice?
3. How far can an MP3 320 decode overshoot the pre-encode target?
4. Does a Section measure the Section rather than the whole file, even when the set is
   hot?
5. Does a Batch export share one gain across a 20 dB spread, and does a subset retry use
   the full plan?
6. What does a digital-silent selection write?

It also records the WAV 24 and FLAC 24 quantisation checks and a Mixdown path check that
exercises the third Export Job.

The harness is not committed. It is a local Python script outside the repository that
imports the shipped modules, builds real Source and Separation manifests through
`ArtifactStore`, and calls the real `run_export_job`, `run_export_batch_job`, and
`run_mixdown_job` with `FfmpegTool`. This record is the evidence, not a benchmark suite.
The harness was rerun on the review-fix commit after the internal batch and Mixdown
boolean was renamed to `normalize`; the measurement tables below were unchanged.

## Host

| Item | Value |
| --- | --- |
| System | Archcraft rolling, Linux `7.3.6-arch1-2`, x86_64 |
| CPU | Intel Core i7-4800MQ, 4 cores, 8 threads, 23 GiB RAM |
| Python | 3.14.6 in the `uv` project venv |
| FFmpeg and ffprobe | system `n9.1` from `PATH`; the pinned vendor set was not present |
| Data | `/tmp` (tmpfs, 12 GiB) |
| App code | review-fix commit `bf8bc8e` on integration tip `1007de1`; harness rerun confirms the measurements below |
| App home | `/tmp/opencode/140-verify/run/home`; no user home or cache was read or written |

The pinned vendor set (`vendor/ffmpeg`, `vendor/deno`) is absent in this environment, so
the application's `binaries.ffmpeg()` and `binaries.ffprobe()` resolve the system `n9.1`
build from `PATH`. This record does not claim a bundled-build result.

## Procedure

### Harness

The harness is outside the repository and is not committed:

```sh
uv run --no-sync python /tmp/opencode/140-verify/peak_normalization_harness.py
```

It sets `STEMFORGE_HOME` to `/tmp/opencode/140-verify/run/home`, generates the fixtures
with `ffmpeg aevalsrc`, commits real manifests, and writes
`/tmp/opencode/140-verify/run/results.json`. Source and Separation manifests carry real
sizes and SHA-256 digests, so the resolving, hash verification, fingerprint, and manifest
code run exactly as they do in the app. The media adapter is the shipped `FfmpegTool`;
there is no fake adapter. Decoded peaks are read by `FfmpegTool.decode_canonical` into a
float32 canonical WAV and then as float32 samples, so the lossy decodes use the same
adapter the app uses. True peak is read with
`ffmpeg -af ebur128=peak=true`, whose summary prints one decimal.

### Fixtures

Every fixture is 44.1 kHz stereo float32 WAV, 2 seconds, generated with FFmpeg
`aevalsrc` and given a 50 ms fade in and out so the start and end discontinuities do not
enter the true-peak measurement. The steady-state peaks are unchanged by the fade.

| Fixture | Signal | Source sample peak | Used for |
| --- | --- | --- | --- |
| Inter-sample | 11.025 kHz sine at 45°, amplitude 0.05 | −29.030899 dBFS | Sample versus true peak |
| Hot | 440 Hz sine, amplitude 2.0 (float32 keeps the headroom) | +6.020598 dBFS | Double-gain check |
| Hot with a quiet Section | 2.0 amplitude to 0.5 s, 0.02 after | +6.020598 dBFS | Section |
| Quiet | 440 Hz sine, amplitude 0.02 | −33.979402 dBFS | WAV 24, FLAC 24, simple MP3 |
| Quiet transient | 440 Hz sine, amplitude 0.02, plus a 0.5 ms click every 100 ms | −13.166012 dBFS | MP3 overshoot |
| Batch loud | 440 Hz sine, amplitude 0.1 | −20.000002 dBFS | Batch balance |
| Batch soft | 440 Hz sine, amplitude 0.01 | ≈ −40.0 dBFS | Batch balance |
| Silence | digital silence | −inf | Silent selection |
| Hot mix | four identical 0.45-amplitude 440 Hz Stems | +5.105448 dBFS sum | Mixdown path |
| Hot-quiet mix | four hot-with-quiet-Section Stems | +5.105448 dBFS sum | Section Mixdown |

## Results

### 1. Sample versus true peak

| Measurement | Value |
| --- | --- |
| Source sample peak (`FfmpegTool.measure_peak`) | −29.030899 dBFS |
| Source true peak (`ebur128=peak=true`) | −26.0 dBTP |
| Manifest `normalization_peak_dbfs` | −29.030899 dBFS |
| Manifest `normalization_gain_db` | +28.030899 dB |
| Decoded sample peak | −0.9999997 dBFS |
| Decoded true peak | +2.0 dBTP |
| True peak above sample peak after normalization | +3.0 dB |

The fixture is a sine at one quarter of the sample rate with a 45° phase. Its samples land
at ±A/√2, so the sample peak is 3.01 dB below the analog peak; the measured gap is
3.03 dB before normalization and 3.0 dB after. The manifest measures and normalizes the
**sample peak**: the decoded file's sample peak is −1 dBFS while its true peak is about
+2.0 dBTP. The target is sample peak, and true peak is not a guarantee. No true-peak
oversampling pass or limiter runs.

### 2. Double-gain check

The hot Artifact set peaks at +6.020598 dBFS. Its recorded Presentation gain is
−7.020598 dB, the same `presentation_gain` policy the pipeline applies when a set exceeds
full scale.

| Run | Manifest `gain_db` | `normalization` | `normalization_gain_db` | `applied_gain_db` | Decoded peak | SHA-256 |
| --- | --- | --- | --- | --- | --- | --- |
| Peak normalize off | −7.020598 | `none` | — | −7.020598 | −0.9999997 dBFS | `1612cb9797a1b9fda8c44fc928d15ac37f0c43bef58c20d532dd39a30eac2cb6` |
| Peak normalize on | −7.020598 | `peak` | 0.0 | −7.020598 | −0.9999997 dBFS | `1612cb9797a1b9fda8c44fc928d15ac37f0c43bef58c20d532dd39a30eac2cb6` |

The measured post-gain peak is exactly −1.0 dBFS, so the normalization gain is zero and
both runs write identical bytes. If the Presentation gain were applied twice, the
normalized file would land near −8.02 dBFS; it does not. The manifest records `normalization_peak_dbfs`
−1.0 and `applied_gain_db` equal to `gain_db`.

### 3. MP3 decoded overshoot

| Fixture | Pre-encode peak (manifest) | Normalization gain | Decoded peak (`FfmpegTool`) | Overshoot above −1 dBFS |
| --- | --- | --- | --- | --- |
| Quiet 440 Hz tone | −33.979402 dBFS | +32.979402 dB | −0.997804 dBFS | +0.002196 dB |
| Quiet click train | −13.166012 dBFS | +12.166012 dB | −0.627248 dBFS | +0.372752 dB |

Both files were normalized to −1 dBFS sample peak before the MP3 320 encoder; the
manifest records the pre-encode peak. The simple tone decoded 0.002 dB above the target,
which is no meaningful overshoot. The transient fixture, a 440 Hz tone plus a 0.5 ms
click every 100 ms, decoded at −0.627248 dBFS, which is 0.373 dB above the target and
still below full scale. The result depends on the encoder and decoder; the application
does not re-encode or limit, and the decoded peak is not a guarantee. No fixture decoded
at or above 0 dBFS.

### 4. A Section

The hot set's whole file peaks at +6.020598 dBFS, so its Presentation gain has already
engaged at −7.020598 dB. The Section is samples 22,050 to 88,200, the quiet
0.02-amplitude tail from 0.5 s to 2.0 s.

| Measurement | Value |
| --- | --- |
| Whole-file peak | +6.020598 dBFS |
| Presentation gain | −7.020598 dB |
| Manifest `normalization_peak_dbfs` | −41.0 dBFS |
| Manifest `normalization_gain_db` | +40.0 dB |
| Manifest `applied_gain_db` | +32.979402 dB |
| Decoded Section peak | −0.9999997 dBFS |

The Job measures the Section after the Presentation gain (−41.0 dBFS), adds +40.0 dB,
and applies −7.020598 + 40.0 = +32.979402 dB once. The written 1.5 second file decodes at −1 dBFS, so
the Section is honored rather than the full-file peak. The manifest carries the Section
start, end, and duration with the normalization fields.

### 5. Batch balance

The Separation has two outputs 20 dB apart. The manifest records the loud output's
`peak_dbfs` as −20.000002, so the full-file batch uses the recorded-peak path and skips
the measurement pass.

| Output | Source peak | `normalization_peak_dbfs` | `normalization_gain_db` | Decoded peak |
| --- | --- | --- | --- | --- |
| Vocals | −20.000002 dBFS | −20.000002 dBFS | +19.000002 dB | −0.9999997 dBFS |
| Instrumental | ≈ −40.0 dBFS | −20.000002 dBFS | +19.000002 dB | −20.9999939 dBFS |

One shared normalization gain, +19.000002 dB, is recorded on both per-item manifests;
the 20 dB source spread survives as a 20.0 dB decoded spread. The failed-only retry exports only the
Instrumental but passes the full two-target plan. Its manifest carries the same
−20.000002 dBFS measured peak and +19.000002 dB gain, and its decoded peak matches the
full run at −20.9999939 dBFS. The subset does not recenter the quiet file to −1 dBFS.

The measurement fallback when `peak_dbfs` is absent, the Section-batch pre-pass, and the
silent-member rule are covered by `tests/integration/test_export_job.py`; this five-run
matrix exercises the recorded-peak path and the full-plan subset.

### 6. Silent selection

| Measurement | Value |
| --- | --- |
| Decoded peak | −inf (every sample is 0.0) |
| `normalization` | `peak` |
| `normalization_target_dbfs` | −1.0 |
| `normalization_peak_dbfs` | `null` |
| `normalization_gain_db` | 0.0 |
| `applied_gain_db` | 0.0 |

The silent file exports successfully and is unchanged. The measurement returns −inf,
which the Job records as a null peak and a zero gain; silence is not treated as an error.
A silent member of an Artifact set does not contribute to the set peak.

### WAV 24 and FLAC 24 quantisation

| Format | Manifest `normalization_peak_dbfs` | Normalization gain | Decoded peak | Difference from −1 dBFS |
| --- | --- | --- | --- | --- |
| WAV 24 | −33.979402 dBFS | +32.979402 dB | −0.9999997 dBFS | +2.9 × 10⁻⁷ dB |
| FLAC 24 | −33.979402 dBFS | +32.979402 dB | −0.9999997 dBFS | +2.9 × 10⁻⁷ dB |

Both lossless formats land at −1 dBFS within 24-bit quantisation; one 24-bit step at full
scale is 1.19 × 10⁻⁷. The remaining difference is numerical, not gain.

### Mixdown path

| Run | `mixdown.sum_peak_dbfs` | `normalization_peak_dbfs` | `normalization_gain_db` | `applied_gain_db` | Decoded peak | Measuring peak stage |
| --- | --- | --- | --- | --- | --- | --- |
| Full hot Mixdown | +5.105448 dBFS | +5.105448 dBFS | −6.105448 dB | −6.105448 dB | −0.9999997 dBFS | No |
| Section Mixdown | +5.105448 dBFS | −21.938202 dBFS | +20.938202 dB | +20.938202 dB | −0.9999997 dBFS | Yes |

The full Mixdown reuses stage one's post-gain sum peak, so it records the gain and writes
−1 dBFS without a second measurement pass. The Section Mixdown measures the staged
Section after the Presentation gain, records the Section peak, and reports Measuring peak
before Encoding. Both runs used `run_mixdown_job`, the real staging mix, and the real encoder.

### Why the MP3 result is pre-encode

The encoder applies the normalization gain to the samples before compression; the
manifest records that pre-encode peak. MP3's psychoacoustic coding and the decoder's
reconstruction can push the decoded peak above the target, so the target is not a
decoded-peak guarantee. The implementation accepts the overshoot and does not re-encode
or limit; the Export sheet's fineprint says that MP3 can decode slightly above the target.

## Gate

The full gate was run from this worktree:

```sh
scripts/check.sh
```

The final run below exited 0:

| Step | Result |
| --- | --- |
| `uv lock --check` | Resolved 109 packages in 1 ms; passed. |
| `uv sync --frozen --inexact` | Checked 97 packages in 1 ms; passed. |
| `uv run ruff format --check .` | 344 files already formatted. |
| `uv run ruff check .` | All checks passed. |
| `uv run mypy src/stemforge` | Success: no issues found in 106 source files. |
| `uv run lint-imports` | 4 contracts kept, 0 broken. |
| `shellcheck -x …` | **Not run**: `shellcheck` is not installed; `check.sh` skipped it. |
| `pwsh` syntax check | **Not run**: `pwsh` is not usable; `check.sh` skipped it. |
| `generate_notices.py --check-release` | `release.toml: ok`. |
| `generate_notices.py --check` | 205 files match. |
| `pytest -m licensing` | 28 passed. |
| `pytest -m unit` | 1985 passed, 3 skipped. |
| `pytest -m ui` | 412 passed. |
| `stemforge --self-test` | 17 ok, 2 skipped, 0 failed; exit 0. |
| vendor verify | Skipped because `vendor/ffmpeg` and `vendor/deno` are not present; development tools resolve from `PATH`. |
| `pytest -m integration` | 259 passed, 12 skipped. |

## Decision

The shipped Peak normalize passes the six checks in this record on this host. The target
is the sample peak at −1 dBFS, and an inter-sample fixture shows the true peak about 3 dB
above it, so true peak is not a guarantee. A hot set whose Presentation gain already
reached the target is written unchanged, proving the Presentation gain is not applied
twice. A quiet file is lifted to −1 dBFS, and WAV 24 and FLAC 24 land there within 24-bit
quantisation. MP3 320 records the pre-encode peak; a simple tone decoded at −0.998 dBFS
with no meaningful overshoot, while a transient fixture decoded at −0.627 dBFS, still
below full scale. A quiet Section of a hot set is measured on its own span and lifted to
−1 dBFS. A Batch export applies one shared normalization gain, preserves a 20 dB
balance, and uses the full plan on a subset retry. A silent selection is written
unchanged with a null measured peak and a zero gain. The Mixdown path reuses its stage-one sum peak for a full file and
measures a Section when one is committed.

## Limits

- One Linux host. The pinned vendor set was absent, so only the system `n9.1` FFmpeg and
  ffprobe were measured. The bundled build must be measured in a release environment; the
  decoded MP3 peak and the true-peak reading can differ by build.
- Synthetic fixtures only. The inter-sample sine makes the sample-versus-true-peak gap
  legible, and the click train makes the MP3 overshoot visible. Real music has different
  peak distributions and phase relationships; no listening test was performed.
- True peak is `ebur128`'s summary at 0.1 dB display. The sample peaks are read from
  decoded float32 samples and are reported to six decimals.
- The MP3 decoded peak is FFmpeg's decode of this LAME encode. Other decoders and players
  can differ, and many players clamp at 0 dBFS.
- The harness builds Source and Separation manifests directly. It does not run Import,
  Separation, Render, the Export sheet, cancellation, or Retry; those paths are covered by
  the unit, UI, and integration tests.
- The subset retry uses the `run_export_batch_job` seam with `targets` set to the subset
  and `plan` set to the full two-target plan, the same call the service makes. It does not
  drive the results bar or the Retry button.
- The Section fixture uses a synthetic amplitude step; the Presentation gain is the same
  `presentation_gain` helper the pipeline records, not a full Separation run.
- The fixture cache and outputs live on `/tmp` (tmpfs), so the disk figures are not a
  cache-on-disk measurement.
