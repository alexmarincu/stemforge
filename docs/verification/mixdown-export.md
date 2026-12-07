# Mixdown export: null tests, clipping, level match, and staging cost

This is the in-tree verification record for the Mixdown amendment in
[ADR-0025](../adr/0025-export-may-derive-a-copy-at-export-time.md) and the correction in
[ADR-0023](../adr/0023-preview-renders-a-temporary-mix.md). It answers five questions
about the shipped code:

1. Does a neutral full Mixdown null against the Original, and does a non-vocal Mixdown
   null against the Instrumental?
2. What happens when the sum exceeds full scale in WAV 24, FLAC 24, and MP3 320?
3. Does the file match the level the Preview plays?
4. What does the all-muted balance do in the engine and in the Job?
5. What does a 30-minute Mixdown cost in disk space and wall time?

It also records one targeted edge case, a hot sum under a negative set gain, that failed
before the staging-format fix.

The harness is not committed. It is a local Python script outside the repository
that imports the shipped modules, builds real manifests, and calls
`run_mixdown_job` with the system or bundled FFmpeg. This record is the evidence,
not a benchmark suite.

## Host

| Item | Value |
| --- | --- |
| System | Archcraft rolling, Linux 7.3.6-arch1-2, x86_64 |
| CPU | Intel Core i7-4800MQ, 8 threads, 23 GiB RAM |
| Python | 3.14.6 in the `uv` project venv |
| FFmpeg and ffprobe | system `n9.1` from `PATH` |
| FFmpeg and ffprobe (bundled) | pinned `n9.0.2-982-g836df4e858` |
| Data | `/dev/sda1` |
| App code | the `stemforge` package in this checkout |

## Procedure

### Fixtures

Every fixture is 44.1 kHz stereo float32 WAV generated with FFmpeg `aevalsrc`. The
source and Separation manifests are real, with per-file sizes and SHA-256 digests, so the
fingerprint and resolving code run exactly as they do in the app. The short fixtures are
2 seconds; the long fixture is 1800 seconds.

| Fixture | Stems | Set gain | Runs |
| --- | --- | --- | --- |
| Neutral | four tones, amplitudes 0.20, 0.25, 0.10, 0.05 at 440, 551, 662, 773 Hz | 0 dB | neutral full sum (WAV 24, FLAC 24); non-vocal sum |
| Six | six tones, amplitudes 0.15, 0.20, 0.10, 0.07, 0.04, 0.03 | 0 dB | non-vocal sum against the Instrumental |
| Hot | four identical `0.45*sin(2π440t)` tones | 0 dB | clipping (WAV 24, FLAC 24, MP3 320) |
| Level | neutral tones | −3 dB | Preview/export level match (FLAC 24) |
| All-muted | neutral tones | 0 dB | engine silence and Job refusal |
| Long | four tones, amplitudes 0.10, 0.12, 0.08, 0.03 | 0 dB | 30-minute staging and time |

The Original master and the Instrumental are generated from the same expressions as the
Stems, so a perfect sum is the expected reference. The neutral full sum includes Vocals;
the non-vocal run freezes Vocals muted and compares Drums + Bass + Other (and Guitar +
Piano for six Stems) with the Instrumental expression.

### Render and analysis

Each Mixdown calls the shipped `run_mixdown_job` with `FfmpegTool` over the system
binaries, a real `ArtifactStore`, an `EXPORT` `JobContext`, and the requested format.
The output is decoded back to float32 with `ffmpeg -f f32le` and compared sample by
sample with the reference. Peaks are the maximum absolute sample in dBFS
(`20*log10(peak)`); the manifest's `sum_peak_dbfs` and `peak_dbfs` are recorded next to
the decoded peak. Clamped samples are those at or beyond full scale after decode.
Wall time is `time.perf_counter()` on this host.

## Results

### Peaks and the Section span

`sum_peak_dbfs`, the post-gain `peak_dbfs`, and `clipping` describe the whole-version mix
measured at stage one, not the Section span. A Section is cut before the set gain in stage
two, so a hot whole-version sum can still export a safe Section; the manifest's `section`
block identifies the span actually written. The dedicated integration test pins that case.

### 1. Neutral full sum against the Original

| Output | Maximum absolute sample error | Original peak | Mixdown peak | Peak difference | Manifest peak |
| --- | --- | --- | --- | --- | --- |
| WAV 24 | 1.49 × 10⁻⁷ | −4.438742 dBFS | −4.438740 dBFS | +1.7 × 10⁻⁶ dB | −4.438741 dBFS |
| FLAC 24 | 1.49 × 10⁻⁷ | −4.438742 dBFS | −4.438740 dBFS | +1.7 × 10⁻⁶ dB | −4.438741 dBFS |

Both runs report `clipping: false`. The error is at the 24-bit quantisation floor (one
24-bit step is 1.19 × 10⁻⁷ at full scale), and the peak difference is numerical noise,
not gain. The neutral full sum nulls against the Original.

### 2. Non-vocal sum against the Instrumental

| Stem set | Mixed roles | Maximum absolute sample error | Mix peak | Instrumental peak |
| --- | --- | --- | --- | --- |
| Four Stems | Drums, Bass, Other | 1.34 × 10⁻⁷ | −7.960623 dBFS | −7.960623 dBFS |
| Six Stems | Drums, Bass, Guitar, Piano, Other | 1.49 × 10⁻⁷ | −7.133899 dBFS | −7.133899 dBFS |

The non-vocal sums null against the Instrumental at the same quantisation floor, so
muting Vocals reproduces the Instrumental's level and waveform.

### 3. Clipping in the three formats

The hot fixture's four Stems sum to 1.8 at the peak, or +5.105448 dBFS; the set gain is
0 dB, so the post-gain peak is the same.

| Format | Post-gain peak (manifest) | Decoded peak | Samples at or beyond full scale | Gain | Normalization |
| --- | --- | --- | --- | --- | --- |
| WAV 24 | +5.105448 dBFS | 0.000000 dBFS | 110,240 of 176,400 | 0 dB | `none` |
| FLAC 24 | +5.105448 dBFS | 0.000000 dBFS | 110,240 of 176,400 | 0 dB | `none` |
| MP3 320 | +5.105448 dBFS | +5.107604 dBFS | 110,240 of 176,400 (not clamped) | 0 dB | `none` |

WAV 24 and FLAC 24 hold every over-scale sample at ±1.0: the maximum error against the
ideal sum is 0.7999997 and the RMS error is 0.456423, which is the clipped part of the
waveform. MP3 320 does not clamp in this FFmpeg build: it preserves the waveform (maximum
error 0.004121, RMS error 0.000131) and decodes at +5.107604 dBFS. No format attenuates:
`gain_db` is 0 and `normalization` is `none` in all three manifests, and the integer
outputs are full scale rather than scaled down. MP3's over-scale condition is visible
only through the decoder, and the Clipping warning and the export log are its only
signals.

### 4. Preview/export level match

The same balance (Vocals 0 dB, Drums −1.5 dB, Bass +0.5 dB, Other 0 dB) was rendered
twice: once through the Preview's `mix_stems` with the −3 dB set gain applied after the
sum, and once through a Mixdown whose stage one measured the sum at 0 dB and whose stage
two applied the −3 dB set gain.

| Path | Decoded peak | Manifest / reported peak |
| --- | --- | --- |
| Preview FLAC (set gain applied) | −7.941288 dBFS | −7.941288 dBFS |
| Mixdown FLAC 24 | −7.941288 dBFS | −7.941288 dBFS (post-gain); −4.941288 dBFS sum |

The peak difference is 0.000 dB. The RMS difference between the two decoded outputs is
−143.65 dBFS (6.57 × 10⁻⁸ linear) against a Preview RMS of 0.156684, which is the
second 24-bit quantisation introduced by the staging FLAC and the final encode. The file
matches what the Preview plays.

### 5. The engine's all-muted silence

With all four Stems muted, the engine returns a 2-second silent FLAC of 9,681 bytes with
a reported peak of `-inf` and a decoded peak of 0.0. The Job refuses the same balance with
`export.mixdown_silent` before it creates staging or touches the destination: the
destination listing is unchanged and `staging/<job_id>/` does not exist. The all-muted
engine silence is not an Export outcome.

### 6. Thirty-minute staging space and time

| Item | Value |
| --- | --- |
| Stems | four 1800.000 s float32 stereo WAVs, 635,040,092 bytes each |
| Staging mix | FLAC, 69,174,735 bytes, peak −9.631583 dBFS |
| Float-WAV staging worst case | 635,040,078 bytes (30 min stereo 44.1 kHz float32) |
| Staging free-space check | `free_space_requirement(estimate_render_bytes(1800))` = 1,222,560,000 bytes (1.139 GiB) |
| Destination free-space check | `required_export_space(1800)` = 639,508,864 bytes (609.9 MiB) |
| Stage one (Mixing) | 9.705 s |
| Encoding start | 9.772 s (destination check at 9.771 s) |
| Tagging | 10.805 s |
| Writing | 12.007 s |
| Total | 31.364 s |
| Output | WAV 24, 476,280,224 bytes, peak −9.631583 dBFS, SHA-256 `13568221a6734178793c907de63ead00cb1abc1f2090584b613025a3918d9220` |
| Disk free before / after | 89,612,222,464 / 89,135,878,144 bytes (change 476,344,320; the output is 476,280,224 bytes and the rest is filesystem and log noise) |
| Staging after | absent |
| Destination partials after | none |

The staging mix stayed FLAC because the neutral sum peaked well below full scale. The
free-space check is still sized for the float-WAV worst case. The Job spent 9.7 s on the
mix (an FFmpeg measure pass and an encode pass), about 1.0 s encoding WAV 24, 1.2 s on
tag verification and hashing, and the rest copying 476 MB to `<name>.partial`, `fsync`,
and renaming. The output is 476,280,224 bytes: 1800 s × 44,100 Hz × 2 channels × 3 bytes
plus the header.

### 7. Bundled FFmpeg build

The pinned `n9.0.2-982-g836df4e858` build was measured on the same host and fixtures,
with the same harness and `FfmpegTool` pointed at the bundled `ffmpeg` and `ffprobe`. It
reproduces the system build's figures:

| Check | System `n9.1` | Bundled `n9.0.2` |
| --- | --- | --- |
| Neutral full sum, WAV 24, maximum absolute error | 1.49 × 10⁻⁷ | 1.49 × 10⁻⁷ |
| Neutral full sum, FLAC 24, maximum absolute error | 1.49 × 10⁻⁷ | 1.49 × 10⁻⁷ |
| Non-vocal four-Stem sum, maximum absolute error | 1.34 × 10⁻⁷ | 1.34 × 10⁻⁷ |
| Non-vocal six-Stem sum, maximum absolute error | 1.49 × 10⁻⁷ | 1.49 × 10⁻⁷ |
| Hot sum, WAV 24 decoded peak | 0.000000 dBFS | 0.000000 dBFS |
| Hot sum, FLAC 24 decoded peak | 0.000000 dBFS | 0.000000 dBFS |
| Hot sum, MP3 320 decoded peak | +5.107604 dBFS | +5.107604 dBFS |
| Hot sum, WAV 24 maximum error against the ideal sum | 0.7999997 | 0.7999997 |
| Hot sum, WAV 24 RMS error | 0.456423 | 0.456423 |
| Preview/export peak difference | 0.000 dB | 0.000 dB |
| Preview/export RMS difference | −143.65 dBFS | −143.65 dBFS |

Every bundled run reports the same `clipping`, `gain_db`, and `normalization` values as
its system counterpart: the hot sum records `clipping: true` with 0 dB gain and
`normalization: none`, and the neutral and level runs record `clipping: false`. MP3 320
again preserves the overshoot rather than clamping it.

### Hot sum under a negative set gain

This case is outside the main matrix, and it was the one measured failure before the
fix. One Stem peaks at +2.0 dBFS and three quiet Stems share its phase; the sum peaks at
+2.411476 dBFS and the set gain is −3 dB, so the post-gain peak is −0.588524 dBFS.

| Measurement | Before the fix | After the fix |
| --- | --- | --- |
| Staging mix | FLAC, saturated | float WAV |
| Manifest `sum_peak_dbfs` | +2.411476 dBFS | +2.411476 dBFS |
| Manifest `peak_dbfs` | −0.588524 dBFS | −0.588524 dBFS |
| Manifest `clipping` | false | false |
| Decoded peak | −3.000000 dBFS | −0.588524 dBFS |
| Maximum error against the ideal scaled sum | 0.2265 | 2.78 × 10⁻⁷ |

`FfmpegTool.mix_stems` now chooses float WAV when either the staged sum peak or the
post-deferred-gain peak is above full scale; the staged audio and the returned peak are
unchanged. The staging file therefore holds the +2.411476 dBFS sum without saturating,
and stage two applies the −3 dB set gain to the intact waveform. The final WAV 24 peak is
−0.588524 dBFS, 2.8 × 10⁻⁷ from the ideal attenuated sum, and the manifest correctly
reports no clipping because the exported level is below full scale. The engine and
Mixdown integration tests pin both the negative and zero deferred-gain decisions.

## Decision

The shipped Mixdown passes the requested checks on this host under both the system and the
pinned bundled FFmpeg build. The neutral full sum nulls
against the Original and the non-vocal sums null against the Instrumental at the 24-bit
floor; the Preview and the file have the same peak and differ only by second-generation
24-bit quantisation; WAV 24 and FLAC 24 clamp at full scale and say so, while MP3 320
preserves the overshoot; the all-muted balance renders silence in the engine and is
refused as an Export; and a 30-minute Mixdown takes about 31 s, stages 69 MB of FLAC
inside a 1.14 GiB reservation, and leaves no staging or partial behind. The hot-sum,
negative-set-gain case now stages float WAV and matches the attenuated sum within
2.8 × 10⁻⁷; the earlier 0.2265 failure is fixed and pinned by the engine and Mixdown
integration tests.

## Limits

- One Linux host. Both the system `n9.1` and the pinned bundled `n9.0.2` builds were
  measured; Windows was not, and the bundled figures above are the same host's.
- Synthetic tones only. They make the sums exact and the comparisons legible, but real
  music has different peak distributions, phase relationships, and masking. No listening
  test was performed.
- The sample error includes 24-bit quantisation and the decoder's float conversion; it is
  not an analogue error.
- MP3 320 is lossy and its decoded peak depends on the decoder. The +5.107604 dBFS peak
  is FFmpeg's decode of this LAME encode, not a guarantee for every player; many players
  clamp at 0 dBFS.
- The staging cost was measured at 30 minutes only. No 4-minute point was repeated, and
  the wall times are this host's, not a guarantee.
- The harness builds Source and Separation manifests directly. It does not run Import,
  Separation, Render, the Export sheet, cancellation, or Retry; those are covered by the
  unit and UI tests.
- The level match used FLAC 24 on both sides. WAV 24 has the same quantisation floor;
  MP3 320 adds its lossy error.
- The negative-gain probe is a targeted case outside the six-case matrix. Its before and
  after runs used the same host and fixture, but it is not a broad matrix.
- The disk figures are on `/dev/sda1`; a tmpfs or a different filesystem would change
  them. The long run used four 30-minute tones, not a real Track.
