# 11. Risks and Technical Debt

| Risk | Effect | Current mitigation |
|---|---|---|
| One Job at a time | A fast Export queues behind a long Separation. | Accepted for predictable cache and worker behaviour; the UI shows queue state and a cancel button. |
| UI polling | Progress can lag by up to 400 ms and every refresh reads snapshots. | Snapshots are immutable and cheap; manifest lookups stay metadata-only. |
| Beta packaging | Linux and Windows builds are recent, unsigned, and large. | Size budgets, `verify_bundle.py`, smoke tests, and an exact release asset set. |
| Unsigned Windows build | SmartScreen warns on first run. | Published SHA-256 sums and an explicit unsigned-build note. |
| Model-weights licence | The weights have no granted licence and are likely non-commercial. | Separate consent, separate download, pinned revision and SHA-256, never redistributed. |
| Thin AppImage | It does not run without host GTK, WebKitGTK, GStreamer, and FUSE 2. | The tarball is primary; `run.sh` falls back to browser mode; the packaging notes say so. |
| NVIDIA/WebKitGTK rendering | WebKitGTK 2.52+ can paint a blank view on NVIDIA/X11. | `WEBKIT_DISABLE_DMABUF_RENDERER=1` by default, with a user override and a documented CPU-rendering fallback; still required on WebKitGTK 2.54.3 with the 470 driver, per [the verification record](../verification/linux-white-window.md). |
| YouTube extractor drift | A YouTube change breaks import until a release updates the pinned yt-dlp. | Exact version pins and a classified extractor-outdated error. |
| No crash reporting | A hard crash leaves only the startup recovery banner and local logs. | Copy-only diagnostics and per-Job logs; nothing is uploaded. |
| 30-minute Mixdown staging | The staging mix is the largest new disk write: a hot 30-minute stereo float-WAV file is about 635 MB, sitting beside the staged export. | The Job checks the staging volume against `estimate_render_bytes` (the float-WAV worst case) plus the 1 GiB floor before mixing; a shortfall is `storage.disk_full` and leaves no destination file. |
| Queued Mixdown after a re-Separation | The frozen fingerprint no longer matches, so the Job fails `export.mixdown_source_changed` and writes nothing. | The action is disabled while a Separation is active or queued; the failure copy tells the user to reopen the sheet and freeze the current Stems. |
| Clipping warning depends on the Preview | The sheet warns from the last measured post-gain Preview peak; with Preview degraded or never rendered it shows no warning, even when the sum clips. | The Job always measures the sum and records both peaks and `clipping` in the export log; the warning is advisory and never blocks. |
| MP3 over-scale output | WAV 24 and FLAC 24 saturate at full scale, but the MP3 encoder can preserve a hot sum, so the decoded peak can read above 0 dBFS and players may clamp or distort. | The Clipping warning and the log's post-gain `peak_dbfs` report the condition while Peak normalize is off; with it on, the written copy is brought to −1 dBFS sample peak, but a decoded MP3 can still read slightly above the target because the gain is pre-encode. |
| Restore offer cost on a cold cache | The first page build validates up to 50 Sources before the modal appears. | Validation is metadata-only and runs after the sweep and cap; the measured probe cache took 2.4 ms at 10 Sources and 12.5 ms at 50 on the verification host ([record](../verification/restore.md)). |

Known gaps, stated as current limits:

- There is no concurrent Job execution, Job resume after a crash, code signing, automatic
  updater, or crash reporter.
- Loudness normalisation, true-peak limiting, dynamic limiting, and per-stem
  normalisation are deliberately absent; Peak normalize is the one explicit Export-time
  sample-peak choice, and it never normalises an Artifact, Preview, or Cache. Multichannel
  audio is downmixed to stereo, and a pass-through Export inherits the 44.1 kHz canonical
  rate.
- The thin AppImage is not a "download and run on any distribution" promise.
- The cache can fill the disk; the user must Remove a Track or Clear cached audio.

[Architecture index](../../ARCHITECTURE.md)
