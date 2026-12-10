# Restore: launch offer, cache-only reopen, and the Windows gate

This is the in-tree verification record for Restore, specified in
[#138](https://github.com/alexmarincu/stemforge/issues/138), decided in
[ADR-0028](../adr/0028-restore-offers-the-last-open-tracks.md), amended into
[ADR-0006](../adr/0006-cache-outlives-workspace.md), and described in
[DESIGN.md](../../DESIGN.md) under **Restore offer** and **Settings, format, and
YouTube rows**. It answers seven questions about the shipped code:

1. What does the launch offer cost on a real committed cache at ten and fifty Sources?
2. Does the real WebKitGTK window open the modal, own focus, and accept a checkbox
   through the keyboard?
3. Do Escape, the close control, and the backdrop dismiss the offer while keeping the
   record, and does a page reload re-ask?
4. Does Restore reopen a moved local Source and an offline YouTube Source without a
   Job, origin read, or network call?
5. Does a saved Output version restore, and does a later switch persist?
6. Does the offer still work with Preview degraded?
7. What is the exact Windows WebView2 release gate?

The probe harness is not committed: it is a local probe home under
`/tmp/opencode/sf-restore-200`, a WebKit remote-inspector driver, and real X key and
pointer events through `xdotool`. There is no browser-mode run in this record; the
native window is the surface that matters for this feature.

## Host

| Item | Value |
| --- | --- |
| System | Archcraft rolling, Linux `7.3.6-arch1-2`, x86_64 |
| CPU | Intel Core i7-4800MQ, 4 cores, 8 threads, 23 GiB RAM |
| Display | Xvfb `:99`, 1440x900x24, X11; `xdpyinfo` 11.0; no window manager |
| WebKitGTK | 2.54.4 |
| pywebview | 6.2.1 |
| GStreamer | 1.28.9 |
| Python | 3.14.6 in the `uv` project venv (system Python 3.14.10) |
| NiceGUI | 4.0.0 |
| pytest | 9.2.0 |
| Tools | `xdotool` 4.20260303.1, `setxkbmap`, `xdpyinfo`, system FFmpeg n9.1 |
| App code | integration tip `b2de60e`; the tree differs from it only by this documentation change |
| App home | `/tmp/opencode/sf-restore-200/home` |

The `uv` venv does not contain PyGObject, so the native runs added the system `gi`
package to the path:

```sh
PYTHONPATH=/usr/lib/python3.14/site-packages
```

That is a probe-host adjustment, not a shipped requirement; the frozen Bundle carries
its own PyGObject.

## Probe home

Three real Sources and one real Render set were committed through the production
`ArtifactStore`, with real `source.json` and `manifest.json` files, actual 1-second
44.1 kHz stereo WAVs, and actual 192 kbit/s MP3 previews. The fixtures are generated
tones, not a Demucs Separation.

| Source id | Title | Recorded origin | Recorded version |
| --- | --- | --- | --- |
| `native-local-a` | Moved local file | `/tmp/opencode/sf-restore-200/missing/moved-local.wav` (absent) | Original |
| `native-youtube-b` | Offline YouTube source | `https://www.youtube.com/watch?v=dQw4w9WgXcQ` | Original |
| `native-render-c` | Saved Render version | `/tmp/opencode/sf-restore-200/missing/saved-render.wav` (absent) | `native-render-c-r3` (+3 semitones) |

The Restore record was seeded through `SettingsStore.set_restore` in rail order
`native-local-a`, `native-youtube-b`, `native-render-c`. Recent files stayed empty. The
settings document was read from disk after each run.

The scan homes are `home-10` and `home-50`. Each was built the same way with 10 or 50
committed Sources, valid metadata (`title`, `artist`, `duration_s`, `sample_rate`,
`channels`), and a Restore record in rail order. The profile is a **probe cache built
for this record**, not a user cache: every Source is a generated one-second tone and
the file contents are identical where the fixture was copied. The per-Source manifest
and metadata checks are the same path the app uses.

The service-level Clear-cache check used `home-prune`, with two Sources
(`prune-live` and `prune-dead`) and a record that named both after one Track was
restored.

## Procedure

### Startup scan

The probe script built the homes, then a separate process opened each home with the
production `WorkspaceService`, `SettingsStore`, and `ArtifactStore` and called
`WorkspaceService.restore_offer()` once as a warm-up, then 20 times with
`time.perf_counter()`. The median is reported; the probe script is
`/tmp/opencode/sf-restore-200/measure_scan.py`:

```sh
uv run --no-sync python /tmp/opencode/sf-restore-200/measure_scan.py
```

### Native WebKitGTK

Xvfb ran `:99` at 1440x900x24. The app ran in its real native WebKitGTK window with
the software GL path and the inspector server enabled:

```sh
Xvfb :99 -screen 0 1440x900x24 -nolisten tcp
DISPLAY=:99 LIBGL_ALWAYS_SOFTWARE=1 PYTHONPATH=/usr/lib/python3.14/site-packages \
WEBKIT_INSPECTOR_HTTP_SERVER=127.0.0.1:9224 \
STEMFORGE_HOME=/tmp/opencode/sf-restore-200/home \
uv run --no-sync stemforge
```

The inspector exposed the page at
`ws://127.0.0.1:9224/socket/1/1/WebPage`. The first event is `Target.targetCreated`;
`Runtime.evaluate` is wrapped in `Target.sendMessageToTarget` and the reply arrives as
`Target.dispatchMessageFromTarget`. That seam read the modal, row titles, checkbox
`aria-checked`, `document.activeElement`, version tabs, `.sf-jobbar`, the toast, the
degraded banner, and the settings row. The settings document was read from disk.

Keys and clicks went to the native window as real X events with `xdotool`; the window
was 1280x820 at screen position 80,40 and there was no window manager. Each run was a
fresh process, so the process-wide dismissal started false. The Romanian run used
`setxkbmap -layout ro` and reset to `us` afterwards.

The degraded-Preview run repeated the native launch with the GStreamer plugin path
emptied:

```sh
GST_PLUGIN_SYSTEM_PATH_1_0=/nonexistent GST_PLUGIN_PATH_1_0=/nonexistent
```

`stemforge --preflight` reported `preview degraded GStreamer is missing wavparse,
mpg123audiodec, autoaudiosink` with that environment, while the window and the page
still opened.

### Clear cache

The service-level check opened `home-prune` with the production service, committed two
Sources, restored one Track, rewrote the record to name both Sources (simulating a
record that outlived a deleted Source), and called `WorkspaceService.clear_cache()`.
The probe is `/tmp/opencode/sf-restore-200/check_clear_cache.py`.

## Results

### 1. Startup scan on a real committed cache

Twenty timed runs after one warm-up, median in milliseconds. The probe cache is the
same manifest path the app uses, but it is not a user's cache.

| Committed Sources | Median | Minimum | Maximum | Mean | Per Source |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 10 | 2.4345 ms | 2.3778 ms | 2.9079 ms | 2.4663 ms | 0.243 ms |
| 50 | 12.5080 ms | 11.8964 ms | 13.2083 ms | 12.5250 ms | 0.250 ms |

The cost is close to linear in the number of entries, about a quarter of a millisecond
per Source on this host. Both medians are inside ADR-0028's recorded startup budget
(about 3 ms at ten and about 16 ms at fifty); the decision wording was left unchanged.

### 2. Launch, focus, and dismissal

| Check | Result |
| --- | --- |
| Modal on launch | `.sf-restore-modal` present with three rows, newest first: Saved Render version, Offline YouTube source, Moved local file. All three checkboxes read `aria-checked="true"`. |
| Candidate metadata | The two local rows carried `music_note`; the YouTube row carried `movie`; every title was the manifest title. |
| Focus on launch | `document.activeElement` was the dialog's `div.q-dialog__inner` with `tabindex="-1"`, inside the open dialog. The first Tab moved to the close button; the next Tab moved to the first checkbox. |
| Checkbox keyboard use | With the first checkbox focused, Space changed its `aria-checked` from `true` to `false`; the other two stayed `true`. Space again restored `true`. |
| Escape | Escape closed the modal (`modal false`), left the empty state visible, left `.sf-jobbar` absent, and left all three record entries on disk. |
| Page reload | `location.reload()` rebuilt the page; the modal did not open again and the empty state remained. The record still held three entries. |
| Backdrop | A click at page (100,100), outside the 560x258 card at page (360,281), closed the modal and left all three record entries. |
| Close control | A click on the close control at page (891,312) closed the modal and left all three record entries, the empty state, and no Job bar. It uses the same `dialog.close()` path as Escape. |

### 3. Restore from the cache

The restore run clicked **Restore selected** with all three rows checked.

| Check | Result |
| --- | --- |
| Tracks opened | Three rail rows in recorded rail order: Moved local file, Offline YouTube source, Saved Render version. |
| Selected Track | The newest chosen Track, Saved Render version, was selected; the detail pane showed it rather than the empty state. |
| Saved version | The `+3` version tab was active, now-playing read `Master · +3`, and the restored Track row read `+3 rendered`. |
| Moved local origin | The recorded origin path was absent, and the Track still opened from the committed canonical and preview. |
| Offline YouTube origin | The YouTube URL was never fetched; the Track opened from the committed canonical and preview. No `yt-dlp` or network line appeared in the app log, and no per-Job log was created. |
| No Job | `.sf-jobbar` count stayed 0 before, during, and after the restore. No Job progress element or Job log existed. |
| No toast | The success path showed no toast; `.q-notification` was empty. |
| No Recent write | `settings.json` `recent` stayed `[]` after the restore. |
| `.used` markers | Before the run, all four markers were set to 2001-01-01. After the restore, `sources/native-local-a/.used`, `sources/native-youtube-b/.used`, `sources/native-render-c/.used`, and `renders/native-render-c-r3/.used` all read `2026-12-10 23:38:10` (+0200), so the Source and selected Render markers were touched. |
| Record projection | The record kept the same three entries in rail order, with the Render key preserved for `native-render-c`. |

### 4. Output-version persistence

| Check | Result |
| --- | --- |
| Restore on a saved Render | The restored `native-render-c` opened on `+3`; the page's active tab and now-playing matched a manual selection. |
| Switch to Original | Clicking the Original version tab wrote `version_key: "original"` for `native-render-c` to `settings.json` while keeping the other two entries. |
| Relaunch after the switch | A fresh process restored the same Track on Original: the Original tab was active and now-playing read `Original`. |
| Missing Render fallback | Covered by the headless suite at `tests/ui/test_restore_flow.py::test_a_saved_render_whose_manifest_or_files_are_gone_restores_on_original`; the native probe did not delete a committed Render mid-run. |

### 5. Pruned and empty records

| Check | Result |
| --- | --- |
| One missing entry | With a fourth record entry `missing-source`, the modal showed the three valid rows and the fineprint `1 track is missing from the cache.`; the record on disk was rewritten to the three survivors only. |
| All entries missing | With a record holding only `missing-source`, no modal opened, no pruned note appeared, the empty state was visible, `.sf-jobbar` was absent, and the record was rewritten to `[]`. |
| Clear list in the modal | Clicking the quiet **Clear list** closed the modal, showed the empty state, toasted `Restore list cleared. Cached audio is kept.`, wrote `restore: []`, and left all three source directories and the render directory in the cache. Recent files stayed empty. |
| Settings row, empty | Storage showed `Restore list` / `Nothing to restore` / `Clear list`, with the Clear button disabled. |
| Settings row, recorded count | With the three-entry record, the same row showed `Restore list` / `3 tracks from last time` / `Clear list`, with Clear enabled. The count comes from the record, not a manifest scan. |
| Settings Clear | Clicking Clear toasted the same message, rewrote `restore: []`, and left the row at `Nothing to restore` with Clear disabled. |

### 6. Romanian copy and layout

The app ran with `"language": "ro"`; the page's `html.lang` was `ro`.

| Check | Result |
| --- | --- |
| Title | `Restabilește piesele deschise` |
| Body | `Redeschide piesele deschise ultima dată, cu versiunea rezultatului selectată.` |
| Actions | `Golește lista`, `Nu acum`, `Restabilește selecția` |
| Diacritics | The rendered modal text contained U+0219 `ș` (three times) and U+021B `ț` (once), and no cedilla forms U+015F or U+0163. |
| Romanian layout keyboard | With `setxkbmap -layout ro`, Tab reached the first checkbox, Space cleared it, and Escape closed the modal with the three-entry record intact. The layout was reset to `us`. |

### 7. Degraded Preview

| Check | Result |
| --- | --- |
| Preflight | `preview degraded GStreamer is missing wavparse, mpg123audiodec, autoaudiosink` with the emptied plugin path. |
| Banner | `Playback isn't available on this system.` plus the GStreamer hint; the page still built. |
| Offer | The three-row modal opened as usual. |
| Restore | The same three Tracks opened; the `+3` saved version was active and now-playing read `Master · +3`. |
| Player | The large play control reported `disabled`, `.sf-player` had no `src`, and no Preview was attempted. |
| No Job | `.sf-jobbar` stayed absent and no toast appeared. |

### 8. Clear cache pruning

The service-level probe restored only `prune-live`, then rewrote the record to name
`prune-live` and `prune-dead` before calling `clear_cache()`.

| Check | Result |
| --- | --- |
| Restore before the clear | `restored: ["Live Track"]`; the projected record was `["prune-live"]`. |
| Clear cache | `removed_sources: ["prune-dead"]`, freed 379,538 bytes; `prune-live` was still present and `prune-dead` was gone. |
| Record after the clear | `["prune-live"]`; the dead entry was pruned. |
| Recent files | Still empty. |

This is a service-level check, not a window run: the native Settings Clear cached audio
action was not repeated, because the UI path calls the same `WorkspaceService.clear_cache`
and the unit suite covers it.

## Gate

The full local gate was run from this worktree:

```sh
scripts/check.sh
```

It completed with exit 0. The commands and results were:

| Step | Result |
| --- | --- |
| `uv lock --check` | Resolved 109 packages; checked 97; passed. |
| `uv sync --frozen --inexact` | Passed. |
| `uv run ruff format --check .` | 336 files already formatted. |
| `uv run ruff check .` | All checks passed. |
| `uv run mypy src/stemforge` | Success: no issues found in 103 source files. |
| `uv run lint-imports` | 4 contracts kept, 0 broken. |
| `shellcheck -x …` | **Not run**: `shellcheck` is not installed on this host; `check.sh` skipped it with `check.sh: shellcheck not found; skipping the shell checks`. |
| `pwsh` syntax check | **Not run**: `pwsh` is not usable on this host; `check.sh` skipped it with `check.sh: pwsh is not usable; skipping the PowerShell syntax check`. |
| `generate_notices.py --check-release` | `release.toml: ok`. |
| `generate_notices.py --check` | 205 files match. |
| `pytest -m licensing` | 28 passed. |
| `pytest -m unit` | 1780 passed, 3 skipped. |
| `pytest -m ui` | 376 passed. |
| `stemforge --self-test` | 17 ok, 2 skipped, 0 failed; exit 0. |
| vendor verify | Skipped because `vendor/ffmpeg` and `vendor/deno` are not present; the development fallback resolves tools from `PATH`. |
| `pytest -m integration` | 219 passed, 12 skipped. |

The separate `uv run pytest -m unit -q` and `uv run pytest -m ui -q` runs were
not repeated because `scripts/check.sh` already ran both markers with the counts
above; the copy-policy, Romanian-catalogue, design-doc, Restore service, and
Restore UI tests are inside those runs.

## Acceptance

| Criterion | Status |
| --- | --- |
| The record has the host, each check, and its result. | Met by this record. |
| The scan is repeated on a real cache at ten and fifty Sources. | Met: a probe cache with real committed manifests and files; recorded above and stated as a probe, not a user cache. |
| Windows WebView2 is recorded as a release gate with the exact checks to repeat. | Met by the procedure below; no Windows host was available, so no WebView2 result is claimed. |
| The record links the specification and ADR-0028. | Met in the introduction. |

## Decision

The Linux WebKitGTK checks pass on this host. The offer opens, owns focus, dismisses
without losing the record, restores a moved local Source and an offline YouTube Source
from the cache without a Job, reopens a saved Output version, keeps the empty state for
an all-invalid record, and still offers and restores with Preview degraded. The two
open items are the Windows WebView2 gate below and the fact that the scan is a probe
cache rather than a long-lived user cache.

## Windows WebView2 release-blocking procedure

No Windows host was available. The release that claims Restore must repeat these checks
on Windows 10 22H2 or Windows 11 x64 with the shipped WebView2 Evergreen Runtime, using
the same probe home and manifest shapes. Record the Windows build, the app version, the
WebView2 Runtime version, the display scaling, and the driver with the result. Pass/fail
is per check; a failure is release-blocking for the Restore claim.

1. On an empty Workspace with a valid record, the Restore modal opens once; the record
   is newest first and every checkbox is checked. A page reload does not re-ask.
2. Focus is owned by the modal; Tab reaches the close control, the checkboxes, and the
   three footer actions. Space toggles the focused checkbox and does not start playback.
3. Escape, the close control, and a backdrop click close the modal and keep the record;
   the empty state remains and no Job bar appears.
4. **Restore selected** opens the chosen Tracks in rail order, selects the newest chosen
   Track, and shows no toast on success. A moved local origin and an offline YouTube
   origin still open from the cache, with no Job, origin read, or network call.
5. A saved Render version restores on that version; switching to Original rewrites the
   record and survives a relaunch. A missing Render opens Original and heals the record.
6. A record with one missing entry shows the fineprint note and does not offer that
   entry again. An all-invalid record shows no modal and no note and is pruned.
7. **Clear list** in the modal and in Settings → Storage clears only the record, shows
   the empty state/row, toasts, and leaves cached audio and Recent files untouched.
8. With Preview unavailable, the degraded banner appears, the offer still opens, and
   Restore opens cached Tracks without a player or a Job.
9. The Romanian catalogue renders the copy with comma-below diacritics, and the modal
   keyboard path works with the Romanian layout.
10. No console errors, no `<audio>` source, and no Job log during any Restore run.

## Limits

- The Linux run used Xvfb, not a physical monitor. WebKitGTK, pywebview, the native
  window, and the X key/pointer events are real, but there is no acoustic or visual
  comparison beyond page state and the root screenshots kept in the probe home
  (`shots/restore-en-restored.png` and `shots/restore-ro-modal.png`).
- The native app needed the system PyGObject on `PYTHONPATH` because this development
  venv does not install the GTK binding; the frozen Bundle does not need that workaround.
- The probe home is a generated one-second-tone cache, not a user's cache. The scan
  values show the production manifest path, not a long-lived library with real audio.
- The scan was run once per size with 20 timed samples after a warm-up; it is not a
  benchmark matrix over filesystems or cold page caches.
- The Clear-cache pruning check is service-level. The native Settings Clear cached audio
  path was not repeated; it calls the same service and is covered by the unit suite.
- The missing-Render fallback is covered by the headless UI suite, not by a native run
  that deleted a committed Render mid-session.
- No browser-mode run was made. The feature is a native-window launch flow, and the
  headless UI suite covers the page seam.
- No Windows host was available. WebView2 is not Chromium-in-a-tab; the gate above is
  the only Windows path, and no WebView2 result is claimed.
