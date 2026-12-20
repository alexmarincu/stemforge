# Accessibility: the page-wide Orca, keyboard, and contrast pass

This is the in-tree verification record for the page-wide Accessibility verification
in [#222](https://github.com/alexmarincu/stemforge/issues/222), under
[#136](https://github.com/alexmarincu/stemforge/issues/136). The scenarios come from
the [Accessibility checklist](../design/10-accessibility-checklist.md); the vocabulary is
[GLOSSARY.md](../../GLOSSARY.md) (**Accessibility**, **Bundle**, **Track**, **Stem**,
**Separation**, **Preview**, **Section**, **Mixer**, **Render**, **Export**, **Job**,
**Restore**, **Diagnostics report**, **Interface language**, **Keyboard shortcut**).
This pass answers:

1. Does Orca on the packaged Linux Bundle cover import, Separation, Preview, Section,
   Mixer, Export, Settings, About, YouTube, Restore, remove, and diagnostics?
2. Does a keyboard-only traversal confirm the focus order, visible focus, dialog
   trapping, focus return, and the absence of traps?
3. Does every shipped text/background pair clear WCAG AA at its used size?
4. What are the Linux results, and what is the exact Windows NVDA gate?

The probe harness is not committed: it is a local probe home under
`/tmp/opencode/sf-a11y-222`, AT-SPI event probes, a WebKit remote-inspector driver,
and real X key events through `xdotool`. This record is the evidence, not a benchmark
suite. No screenshot asset is committed.

## Host

### Linux

| Item | Value |
| --- | --- |
| Operator | Alex (listening confirmation on 2026-12-18; mechanical rows captured by the agent on 2026-12-17) |
| Date | 2026-12-17 |
| System | Archcraft rolling, Linux kernel `7.3.6-arch1-2`, x86_64 |
| CPU / RAM | Intel Core i7-4800MQ (8 threads) / 23 GiB |
| Display | Xvfb `:99`, 1440x900x24, X11; no window manager |
| WebKitGTK | 2.54.4-1 (pywebview 6.2.1, GTK 3.24.52-2) |
| GStreamer | 1.28.9 (host-provided; plugin stack verified through preflight) |
| Audio | PulseAudio-compatible server on PipeWire 1.6.12 |
| Python / NiceGUI | frozen Bundle on Python 3.14, NiceGUI 4.0.0 |
| Orca | 51.2-1 (AT-SPI2 2.62.2) |
| Speech stack | speech-dispatcher 0.12.1-3, eSpeak NG 1.52.0, python-atspi 2.58.2-1 |
| Bundle | `StemForge-0.3.1-linux-x86_64` built at `afdadda` (`03d8910` plus the verification fixes) with `bash packaging/linux/build.sh --bundle-only --skip-host-abi`; PyInstaller 6.22.3; 1,099,012,885 B of the 1,150,000,000 B budget |
| Build note | `--skip-host-abi` was required locally because the checked-out vendor Rubber Band binaries target this host (glibc 2.38/2.43) rather than the 2.35 release floor; every other `verify_bundle.py` gate passed |
| Launch | `env -u NO_AT_BRIDGE DISPLAY=:99 LIBGL_ALWAYS_SOFTWARE=1 WEBKIT_INSPECTOR_HTTP_SERVER=127.0.0.1:9223 STEMFORGE_HOME=<probe-home> ./run.sh` |

### Windows

| Item | Value |
| --- | --- |
| Operator | Alex |
| Date | 2026-12-18 |
| System | Windows 10 Pro 23H2, OS Build 22631.2715, x64 |
| WebView2 | Evergreen Runtime 159.0.4402.55 |
| Display | 100% scaling |
| Audio devices | IDT High Definition Audio CODEC; USB Audio Device; NVIDIA High Definition Audio |
| NVDA | 2026.3.2 portable (installer `nvda_2026.3.2.exe`, SHA-256 `daf2abfe6f94ba4cb842d39f1a65224a6c6954ad1cb965332d554b70169bd13e`; log `nvda-a11y.log`) |
| Bundle | `StemForge-0.3.1-win64-portable.zip` (370,423,695 B, SHA-256 `0b776a5cf6c12e33730dc78b0c583ea910de0999eb1141b19384bc22817ed4ce`) from CI run [50264786985](https://github.com/alexmarincu/stemforge/actions/runs/50264786985) on `ci/windows-webview2-pin-222` commit `4f7a24f` (PR [#227](https://github.com/alexmarincu/stemforge/pull/227)) |
| Build note | The accessibility branch is `7a81c36`; the only difference on the verification branch is the WebView2 bootstrapper pin refresh (`packaging/windows/webview2.lock.json` and its unit pin) after Microsoft rotated the fwlink download, which failed the first Windows run. The portable ZIP app payload is the accessibility branch build. |
| Probe home | Staged copy of the Linux probe home on the shared drive (`stemforge` home via `STEMFORGE_HOME`); the operator imported `Clip30.wav` and ran a real Standard Separation offline from the staged `htdemucs` weights |

## Probe home

`STEMFORGE_HOME` was a fresh directory built through the production `WorkspaceService`
and `ArtifactStore`, not synthetic service state:

| Item | Value |
| --- | --- |
| Track `Song` | 60 s, 44.1 kHz stereo, 440 Hz sine WAV, imported headlessly; real `htdemucs` Separation (`97 s` wall) and one Render at `+3` semitones / `90%` (`16 s` wall) committed |
| Track `Orphan` | 12 s 660 Hz WAV, imported then its origin file deleted so the Recent row tests the missing state |
| YouTube Track | `yt-dQw4w9WgXcQ` imported once through the production YouTube Job; cached source restores without a network call |
| Restore record | Song on its `+3 · 90%` Render, Orphan, YouTube — three entries, newest first |
| Model weights | `htdemucs` (84,025,440 B) copied into `data/models`; `htdemucs_ft` and `htdemucs_6s` absent so the model gate is reachable |
| Suggested states | The low-disk banner appeared naturally on the `/tmp` tmpfs (warn surface); a Track imported and removed by the agent through the native Open dialog covered import and remove confirmation |

## Procedure

The canonical scenario list. Each ID is referenced by the Results tables.

| ID | Surface | Scenario | Expected | Checklist |
| --- | --- | --- | --- | --- |
| G1 | Page | Landmarks and headings | One `h1` for the selected Track; landmarks Tracks and Recent files, Tracks, Recent, Workspace, Transport; card headings nested; Orca announces them | Names, Roles |
| G2 | Page | Focus order | Tab order follows the visual layout from rail through Workspace; every stop has a name, role, and state | Focus order |
| G3 | Page | Focus visibility | Focus outline, button fill, waveform/handle rings, and the revealed remove control are visible on every focusable control | Focus visibility |
| G4 | Page | State not by colour alone | Toggles expose pressed/checked; missing and off rows and unavailable outputs carry state text | Roles, states |
| G5 | Page | Keyboard shortcut off switch | Settings → Keyboard shortcuts off removes hints and `aria-keyshortcuts`; on restores | Keyboard operation |
| G6 | Page | Reduced motion | With the animation preference off, playhead/played-edge and dialog transitions are suppressed; controls still update | Reduced motion |
| G7 | Page | Announcements | Job start and each stage change speak once through the polite status region; ticks stay silent; completion/failure/cancel speaks once through an alert | Announcements |
| R1 | Restore | Launch modal | Named modal, newest first, all checked; focus is owned and Tab cycles inside; Space toggles a checkbox with state; Escape closes and keeps the record; relaunch re-offers; Restore selected opens Tracks in rail order and selects newest, no toast | Names, Roles, Focus, Keyboard |
| I1 | Import | Local import | Add opens the native Open files dialog; choosing a file adds and selects the Track; cancel returns to the opener | Names, Keyboard |
| I2 | YouTube | Modal and validation | Named modal, labelled link field, notice; invalid link shows the field error (alert); Escape closes and returns focus | Names, Roles, Focus |
| I3 | YouTube | Live import | A valid link starts a Job; stages speak; the Track appears | Announcements |
| S1 | Separation | Stems surface | Original version lists Stems with named Play/Export actions and a Mixer card; Show more stems expands | Names, Roles |
| S2 | Separation | Model gate | Selecting an uninstalled model shows the inline gate with heading, summary, licence details, Download model, and Copy diagnostics; no Job starts | Roles, states |
| S3 | Separation | Real Standard Separation | A real Standard Separation on `Clip30` from the staged `htdemucs` weights commits Stems; progress and completion announce once | Roles, Announcements |
| V1 | Preview | Transport playback | Space toggles playback; Play/Pause has its name and description; audio plays on the Bundle | Names, Keyboard |
| V2 | Preview | Seek slider | Left/Right seek and Shift+Left/Right fine seek; spoken and visible times follow the slider | Roles, states |
| V3 | Preview | A/B and Output rows | A/B toggles expose state; disabled 100% Render describes why; each output row has named Play/Export actions | Names, states |
| C1 | Section | Boundaries and export | Section in/out commit times; handles move 10 ms with arrows and announce the value; Clear/Export Section enable; Export Section sheet closes on Escape and returns focus | Roles, Keyboard |
| M1 | Mixer | Rows and gain | Mixer toggle exposes pressed; Mute/Solo are named per Stem and expose state; gain sliders announce dB and bounds; Reset/Export mixdown reachable | Names, states |
| T1 | Pitch & Speed | Controls and Render | Stepper names; Speed slider and presets announce values; Render names its pair and starts a Job | Names, Keyboard |
| E1 | Outputs | Version tabs | Tabs expose pressed state; switching updates the rows | Roles, states |
| E2 | Export | Sheet controls | Named sheet; format radios named/checked; Normalize checkbox named; Save original and Cancel/Export reachable; Escape returns focus | Names, Roles |
| E3 | Export | Single Export | Native save dialog; completion toast (alert) read once | Keyboard, Announcements |
| E4 | Export | Refused save name | `.wav` is refused, sheet stays open, no file written, warning toast read | Roles, Announcements |
| E5 | Export | Batch export | Export all outputs lists the five Stem names; Export 5 files writes them; status bar lists items and Dismiss | Names, Announcements |
| G8 | Settings | Dialog structure | Named dialog; STORAGE, SEPARATION MODELS, BEHAVIOUR, EXPORT, PREVIEW, SUPPORT; Tab cycles; Escape returns focus | Names, Focus |
| G9 | Settings | Controls | Storage/model actions named; Language combo announces options; shortcuts and YouTube switches announce on/off; invalid template shows an alert and keeps the last valid value | Names, states |
| G10 | Diagnostics | Modal and copy | Named modal; notice; readonly Diagnostics textarea; Copy updates a live status to "Copied."; Escape returns focus to the opener | Names, Announcements |
| A1 | About | Dialog | Named dialog; headings and document buttons; Escape returns focus | Names, Focus |
| K1 | Shortcuts | Dialog | `?` opens a named dialog; Escape closes and returns focus; Tab cycles | Names, Focus, Keyboard |
| X1 | Remove | Confirmation | Remove Song opens "Remove Song?"; Escape returns focus; confirm removes the Track and cached audio | Names, Focus |
| L1 | Interface language | Romanian | Switch to Română reloads with `lang="ro"`; Romanian names with diacritics; Orca switches voice; switch back restores English/system | Names, copy |
| P6 | Page | Reduced motion check | The real platform preference reaches WebKit and suppresses motion | Reduced motion |

## Results — Linux (Bundle `StemForge-0.3.1-linux-x86_64`, Orca 51.2)

Status codes: **Pass**; **Pass + fixed** (defect found and fixed in `afdadda`); **Platform**
(configured and exposed correctly, but the Linux screen reader does not present it —
see #226). Orca's debug log recorded every SPEECH OUTPUT; the AT-SPI watcher recorded
focus and state events.

Operator listening confirmation (2026-12-18, real `:0` session, final Bundle and probe
home): the Restore dialog and page text were audible and intelligible; the rail, Tracks,
Recent rows, transport playback, Mixer, Pitch & Speed, Section, Separation gate, Export
sheet, Settings controls, and dialog focus return all sounded right ("all fine" / "rest
is ok"). The operator independently confirmed that the inline error message was **not**
spoken, matching the **Platform** row for alerts (#226). The error was the only defect
the operator reported during the listening session.

These rows record the packaged Linux Bundle built at `afdadda`; post-pass changes
landed on the branch tip afterward and are listed under **Post-pass review follow-up**
below, not as part of this pass.

| ID | Observed | Status |
| --- | --- | --- |
| G1 | Role tree shows landmarks `Tracks and Recent files`, `Tracks`, `Recent`, `Workspace`, `Transport`, `Section`, `A/B`; one `h1` for the selected Track; card headings nest h2→h3→h4. Orca announces landmarks on entry (for example "navigation Tracks"). | Pass |
| G2 | 88-stop Tab traversal from Import audio matches the visual layout: rail (Import audio, Import from YouTube, each Track row/Play/Remove, Recent rows/Remove, Show all, Keyboard shortcuts, Settings, About) → banner Dismiss → Open Settings → Remove Song → Play → Playback position → Section handles → Section in/out → A/B → Mixer → Export → Mixer card (Export mixdown, Reset, each Stem's Mute/Solo/gain) → Lower/Raise → Speed slider and presets → Render → Separation models → Separate again → Output version tabs → Export all outputs → per-row Play/Export → Show 3 more stems. The cursor stops on the document body once after the last page control before wrapping. | Pass |
| G3 | Focus is revealed by the 2 px accent outline on buttons, rows, entries, and sliders; the remove control is revealed by `:focus-within`; `test_theme.py` pins the reveal stylesheet. | Pass |
| G4 | Toggles expose pressed/checked and are spoken as such ("pressed", "not pressed", switch "on/off"); the missing Recent row is named `Orphan missing · retry`; the disabled 100% Render names its reason in the description; the Fine-tuned gate announces its text. | Pass |
| G5 | Settings → Keyboard shortcuts switch announced off/on while retaining focus; with shortcuts off the `?`/letter keys are inert (keyboard-shortcuts record covers the claim map). | Pass |
| G6 | `enable-animations=false` was exposed to the Bundle in a separate launch and `prefers-reduced-motion: reduce` matched; transitions were suppressed and controls updated. | Pass |
| G7 | The polite status region is present from first build and updated by the Job announcer, and toasts carry `role=alert`; **Orca spoke none of the Job starts, stage changes, completions, cancellations or failures**. A plain visible `role=status` and a plain `<div role=alert>` injected into the same WebKit page were also silent: WebKitGTK emits no `object:text-changed:insert` events for DOM text updates, and Orca's LiveRegionPresenter ignores `children-changed`. | Platform (#226; native bridge follow-up below) |
| R1 | Dialog opens named "Restore open tracks", items YouTube, Orphan, Song all checked. Orca reads the modal title and content (title twice; icon ligatures included; icon ligatures removed in the speech follow-up below). Space on Orphan toggles and speaks "not checked"/"checked". Tab order Dismiss → three checkboxes → Clear list → Not now → Restore selected → wraps to Dismiss (focus never leaves the dialog). Escape closes and keeps the record; relaunch re-offers it; Restore selected opens the three Tracks, selects YouTube, speaks the window title, no toast. | Pass + fixed (focus trap) |
| I1 | Import audio opens the host GTK "Open files" dialog named and keyboard-operable (file list errors are spoken by Orca as chooser text). Choosing Turnip.wav imports and selects it ("StemForge — Turnip", Focus returns to body instead of the opener after cancel). | Pass (focus return in #225) |
| I2 | "Import from YouTube" opens a named modal with heading, notice, Dismiss, `YouTube link` entry, Import. Invalid link "not a url" shows "That doesn't look like a YouTube link." plus Details; the error label now carries `role=alert`. Orca gave no spoken feedback for the alert (platform), focus stayed on Import, and Escape closed the modal with focus on the document body instead of Import from YouTube. | Pass + fixed (alert role; focus return in #225; speech follow-up below) |
| I3 | The cached YouTube Track was restored from the probe home and its modal/row were exercised; a live UI YouTube import was not re-run during the listening pass (the network import was exercised during probe preparation through the same Job). | Not exercised on UI |
| S1 | Original version lists Original, Vocals, Instrumental and "Show 3 more stems"; Mixer card appears with rows for Vocals, Drums, Bass, Other; each row has named Play/Export actions. | Pass |
| S2 | Selecting Fine-tuned replaces the Separate action with the inline gate: heading "Separation model not installed", summary, metadata, Licence details disclosure, Copy diagnostics, Download model, Licence details; no Job starts. Switching back to Standard hides the gate. | Pass |
| V1 | Space over the workspace starts playback (`<audio>` playing, `currentTime` advancing) and pauses it; Play/Pause has description "Play/Pause (Space)". Pressing Enter on Play/Pause starts playback and drops focus to body (see #225). | Pass + fixed (Bundle preview) |
| V2 | Playback position is a named native range with description "Seek (←/→) · Fine seek (Shift+←/Shift+→)". Arrows seek; the spoken value and visible elapsed label update ("0:04"); focus stays on the slider. | Pass + fixed (stale `aria-valuetext`/label) |
| V3 | A/B toggles expose pressed; disabled 100% Render describes "A/B needs a Render set at 100% Speed."; output rows have named Play/Export actions. | Pass |
| C1 | Section entries commit and normalise (`0:10.000`, `0:20.000`); handles expose `aria-valuenow`/`aria-valuetext`; arrows moved the in handle 10 ms each and Orca spoke "0:00.010"/"0:00.020"; Clear/Export Section enabled; Export Section sheet is named, names its scope toggles, format radios, Normalize checkbox and file summary; Escape returned focus to Export Section. | Pass |
| M1 | Mixer toggle Enter set pressed and source "Mixer · Original" (focus dropped to body and Orca gave no state announcement — #225); Mute Vocals Enter set pressed and the button reports "pressed" plus the shortcut hint on refocus; Solo/Mute/gain sliders are named with min/max/valuenow/valuetext; gain Up announced "+0.5 dB" and moved the slider value, then the control was replaced and focus dropped to body (#225). | Pass + fixed (labels/roles; focus in #225) |
| T1 | Lower/Raise by one semitone are named; Speed slider announced "99%" and retained focus; preset Enter set 90% pressed and dropped focus (#225); Render +1 · 90% is named with its pair and started the Render Job (completed in 60 s, new +1 · 90% version tab appeared). | Pass (focus in #225) |
| E1 | Version tabs expose pressed state; switching Original ↔ +3 · 90% updates the workspace; focus dropped to body after activation (#225). | Pass (focus in #225) |
| E2 | Export sheet is named; format radios are named and checked ("Export format: WAV 24-bit"); Normalize checkbox named; Imported file block present; Escape closes and returns focus to Export. Space on radio/checkbox after arrow movement dropped focus to body (#225). | Pass + fixed (dialog trap; focus in #225) |
| E3 | Native Save dialog named "Save file"; typed FinalPos.wav in `/tmp/opencode/sf-a11y-222/out`; Export 1.34 s; completion toast role=alert "Exported to …" with ink message and close button on GOOD (9.03:1). Orca did not speak the alert (#226; native bridge follow-up below). | Pass + fixed (contrast; speech follow-up below) |
| E4 | Typing `.wav` in the native save dialog went through the empty-base refusal: no file written, sheet stayed open, warning toast role=alert "Enter a file name."; message 12.87:1 and close button ink 12.44:1 after the fix. Focus dropped to body when the toast rebuilt the sheet (#225). | Pass + fixed (contrast; speech follow-up below) |
| E5 | Export all outputs sheet lists the five Stems and total size; Export 5 files wrote all five WAVs; Export status bar shows the summary, per-item names, and Dismiss. Orca did not speak the completion (#226; native bridge follow-up below). | Pass + fixed (toast contrast; speech follow-up below) |
| G8 | Settings dialog named "Settings" with headings Settings, STORAGE, SEPARATION MODELS, BEHAVIOUR, EXPORT, PREVIEW, SUPPORT; Tab cycles Close → Dismiss (focus stayed in the dialog); Escape returned focus to the Settings button. Orca reads the whole ~1800-character dialog content on open (#226; initial focus is the title heading in the follow-up below, with Orca's new-ancestor content still noted). Dialog text now uses the `--text` token. | Pass + fixed (trap, text token; dialog focus/icons follow-up below) |
| G9 | Storage/model buttons named; Language combo announces "List with 3 items" and options, Escape returns to the combo; Keyboard shortcuts and YouTube import switches announce on/off; invalid template `{track` showed "Every { needs a matching }." with `role=alert` and kept the last valid template; Reset to default reachable. Orca does not speak the inline alert (#226; native bridge follow-up below). | Pass + fixed (alert role; speech follow-up below) |
| G10 | Diagnostics modal named "Diagnostics"; notice "Contains local file paths. Review before sharing."; read-only textarea named Diagnostics; Copy wrote the clip and status became "Copied." with `role=status aria-live=polite`; Escape returned focus to Copy diagnostics in Settings, then Escape returned to the Settings button. Orca did not speak the status update (#226; native bridge follow-up below). | Pass + fixed (status role; speech follow-up below) |
| A1 | About dialog named "About" with APP / SEPARATION MODELS headings, View Licence, View Third-party notices, View Corresponding source, Open licences folder, Close; Escape returned focus to About. Dialog text read as a whole (#226; heading focus in follow-up below). | Pass |
| K1 | `?` opened "Keyboard shortcuts" with TRANSPORT, OUTPUTS, MIXER, HELP headings; Escape closed it and returned focus to About; Tab cycles inside. | Pass + fixed (trap) |
| X1 | Remove Song opens "Remove Song?" with Cancel/Remove; Escape returned focus to the rail Remove Song. Confirming removal of the imported Turnip Track removed the Track and its cached source and selected Song, speaking the window title; focus landed on the document body (#225). | Pass (focus in #225) |
| L1 | Switching Interface language to Română reloaded in Romanian with `document.documentElement.lang == "ro"` and translated names (Importă audio, Piese, Randează, Setări, Despre, Detalii licență…); Orca spoke translated text content with speech-dispatcher language `ro` in the later language probe. Corrected finding: WebKitGTK exposes `locale=ro` and text attribute `language:ro`; buttons and UI-element names stayed `en-us` because Orca's `auto-language-switching-ui` defaults off. No app-side language hack is applied. The reload dropped the selected Track/workspace view while the rail kept the Tracks and returned focus to body (#225). Switching back to System restored `lang="en-GB"`. | Platform (Orca UI-element setting) + #225 |
| P6 | Tested in a separate Bundle launch with a temporary `XDG_CONFIG_HOME` setting `gtk-enable-animations=0`; WebKit reported `prefers-reduced-motion: reduce`, the playhead/played-edge and dialog transitions were suppressed, and the controls still updated. | Pass |

## Contrast

Method: every text token is paired with the surface it renders on, translucent
tints (`accent-soft`, 12% over PANEL/WELL/PANEL2) are composited over the opaque
surface, and the WCAG relative-luminance formula is applied. Sized thresholds: all
shipped text is below the 24 px / 18.66 px-bold large-text line, so every pair is
held to 4.5:1 (the 20–24 px headings clear 4.5 too, well above the 3:1 large-text
rule). The same matrix is pinned in `tests/unit/test_theme.py::test_every_shipped_text_pair_clears_wcag_aa`; the live rendered pairs were sampled in each
state (Restore, workspace, Settings, About, Diagnostics, Export, Refused, Batch,
YouTube) and no failing pair remained after the fixes.

| Pair (foreground on background) | Foreground | Background | Ratio |
| --- | --- | --- | --- |
| `TEXT on BG` | #e6e9ef | #0e1014 | 15.66:1 |
| `TEXT on RAIL` | #e6e9ef | #11141a | 15.16:1 |
| `TEXT on PANEL` | #e6e9ef | #151920 | 14.49:1 |
| `TEXT on PANEL2` | #e6e9ef | #1b2029 | 13.43:1 |
| `TEXT on WELL` | #e6e9ef | #12161d | 14.91:1 |
| `TEXT on BAD_BG` | #e6e9ef | #241617 | 14.36:1 |
| `TEXT on WARN_BG` | #e6e9ef | #1d1a12 | 14.28:1 |
| `TEXT on ACCENT_SOFT over PANEL` | #e6e9ef | #302a27 | 11.62:1 |
| `MUTED on BG` | #98a2b3 | #0e1014 | 7.39:1 |
| `MUTED on RAIL` | #98a2b3 | #11141a | 7.16:1 |
| `MUTED on PANEL` | #98a2b3 | #151920 | 6.84:1 |
| `MUTED on PANEL2` | #98a2b3 | #1b2029 | 6.34:1 |
| `MUTED on WELL` | #98a2b3 | #12161d | 7.04:1 |
| `MUTED on BAD_BG` | #98a2b3 | #241617 | 6.78:1 |
| `MUTED on WARN_BG` | #98a2b3 | #1d1a12 | 6.75:1 |
| `MUTED on ACCENT_SOFT over PANEL` | #98a2b3 | #302a27 | 5.49:1 |
| `DIM on BG` | #7f8a9b | #0e1014 | 5.45:1 |
| `DIM on RAIL` | #7f8a9b | #11141a | 5.28:1 |
| `DIM on PANEL` | #7f8a9b | #151920 | 5.04:1 |
| `DIM on PANEL2` | #7f8a9b | #1b2029 | 4.68:1 |
| `DIM on WELL` | #7f8a9b | #12161d | 5.19:1 |
| `ACCENT on RAIL` | #f2a65a | #11141a | 9.11:1 |
| `ACCENT on PANEL` | #f2a65a | #151920 | 8.71:1 |
| `ACCENT on ACCENT_SOFT over PANEL` | #f2a65a | #302a27 | 6.98:1 |
| `ACCENT on ACCENT_SOFT over WELL` | #f2a65a | #2d2724 | 7.27:1 |
| `GOOD on BG` | #5ec99a | #0e1014 | 9.34:1 |
| `GOOD on PANEL` | #5ec99a | #151920 | 8.64:1 |
| `BAD_TEXT on PANEL` | #f3a5a5 | #151920 | 9.01:1 |
| `BAD_TEXT on BAD_BG` | #f3a5a5 | #241617 | 8.93:1 |
| `BAD_ACTION on BAD_BG` | #c9a6a6 | #241617 | 7.89:1 |
| `BAD_DIM on RAIL` | #a97f7f | #11141a | 5.29:1 |
| `BAD_DIM on PANEL` | #a97f7f | #151920 | 5.06:1 |
| `BAD_DIM on BAD_BG` | #a97f7f | #241617 | 5.02:1 |
| `WARN on RAIL` | #e4d3a9 | #11141a | 12.46:1 |
| `WARN on PANEL` | #e4d3a9 | #151920 | 11.91:1 |
| `WARN on WARN_BG` | #e4d3a9 | #1d1a12 | 11.74:1 |
| `WARN on WELL` | #e4d3a9 | #12161d | 12.25:1 |
| `INK on ACCENT` | #1d1204 | #f2a65a | 9.10:1 |
| `INK on BAD` | #1d1204 | #ef7070 | 6.33:1 |
| `INK on GOOD` | #1d1204 | #5ec99a | 9.03:1 |
| `INK on WARN` | #1d1204 | #e4d3a9 | 12.44:1 |
| `INK on MUTED` | #1d1204 | #98a2b3 | 7.15:1 |

Defects measured and fixed in `afdadda`:

| Before | Ratio | After |
| --- | --- | --- |
| Primary filled buttons (Import audio, Render, Restore selected…) rendered Quasar's white on `--accent` because Quasar's layered `.text-white !important` beat the unlayered override | 2.02:1 | In overrides layer → `--ink` on `--accent` 9.10:1 |
| Filled negative buttons white on `--bad` | 2.91:1 | `--ink` on `--bad` 6.33:1 |
| Positive toast message white on `--good` | 2.04:1 | `--ink` on `--good` 9.03:1 (live verified) |
| Positive toast close button `--muted` on `--good` (Quasar actions use primary accent; inheriting it would be 1.5:1) | 1.26:1 | `--ink` on `--good` 9.03:1 (live verified) |
| Warning toast close button `--muted` on `--warn` | 1.74:1 | `--ink` on `--warn` 12.44:1 (overrides layer; pinned in the matrix) |
| Dialog text outside `.sf-shell` inherited Quasar body white (#fff on panel, passing but off-palette) | 17.62:1 on `--panel`, 18.13:1 on `--well` | `.sf-card` now carries `color: var(--text)`; sampled 14.49:1 / 14.91:1 |

Not measured: non-text contrast (focus rings, state dots, control outlines) is
outside this ticket's contrast acceptance and is named in Limits; hover/focus
`color-mix(currentColor 15–22%, transparent)` button overlays are transient states
and are not in the 4.5:1 matrix.

## Keyboard focus order

The full 88-stop traversal is reproducible on the probe home; the order (name/role
and screen coordinates) was captured by an AT-SPI focus watcher. The rail precedes
the Workspace, which matches the visual left-to-right layout; inside the Workspace
the order matches the top-to-bottom cards. The full list is:

```text
Import audio → Import from YouTube → [per Track: row, Play, Remove] → [per Recent:
row, Remove] → Show all → Keyboard shortcuts → Settings → About → banner Dismiss →
Open Settings → Remove Song → Play → Playback position → Section in handle →
Section out handle → Section in → Section out → A/B Original → (disabled 100%
skipped) → Mixer → Export → Mixer card: Export mixdown, Reset, [per Stem: Mute,
Solo, gain slider] → Pitch: Lower, Raise, Speed slider, 7 speed presets, Render →
Separation: Standard, Fine-tuned, Six stems, Separate again → Outputs: version
tabs, Export all outputs, [per row: Play, Export], Show 3 more stems → body.
```

## Findings

Fixed in place during the verification pass (commit `afdadda`; tests added in
`tests/unit/test_theme.py`, `tests/unit/test_frozen_contract.py`,
`tests/ui/test_accessibility.py`, `tests/ui/test_youtube_row.py`,
`tests/ui/test_settings_dialog.py`, `tests/ui/test_diagnostics.py`):

1. **Bundle Preview crashed the web process.** PyInstaller's `pyi_rth_gstreamer`
   runtime hook ran in the native-window multiprocessing child, which never calls
   `configure()`, so WebKitWebProcess inherited bundle-only `GST_PLUGIN_PATH` and an
   empty `GST_PLUGIN_SYSTEM_PATH`; the first audio element killed the web process.
   Excluding the `gi.repository.Gst*` namespaces from the frozen graph removes the
   hook; host GStreamer is used per ADR-0011 and Progress/Play/Stem audio works.
2. **Primary/negative filled button contrast** — layered ink override (above).
3. **Toast message and close-button contrast** — layered ink override for the
   typed notification surfaces (above).
4. **Dialog text palette** — `.sf-card { color: var(--text) }`.
5. **Dialog focus trap hole** — Tab from the last control landed on the document
   body before wrapping; `DIALOG_FOCUS_TRAP_JS` keeps Tab cycling in the topmost
   open `role=dialog aria-modal=true` surface. Verified on Restore and Settings.
6. **Inline field errors had no live role** — YouTube field error, Settings export
   template error, and `CodedFailureNotice` now carry `role=alert`; the YouTube
   status label carries `role=status aria-live=polite`.
7. **Diagnostics Copy feedback** — the "Copied." status now carries
   `role=status aria-live=polite`.
8. **Seek slider stale spoken time** — `SEEK_PROGRESS_JS` updates `aria-valuetext`
   and `_seek` updates the elapsed label, so a stopped slider announces the time
   under the thumb instead of repeating "0:00".

### Post-pass review follow-up (not in the recorded builds)

After the Linux Bundle (`afdadda`) and Windows Portable app code (`7a81c36`) were
recorded, the branch tip received follow-up changes: the shared focus-preservation
mechanism and explicit `focus_key()` identities on every control a server refresh
can replace; one vanished-target fallback chain (selected Track row →
Import audio → dropzone → first focusable control); explicit focus restores after
native Open/Save/Folder dialog cancellation, refusal, or error and to the sheet
opener after an accepted save closes Export; shared dismiss controls; `role=alert`
on the Export submit and Mixer errors; stage-aware Job start announcements and
batch-item stage entry; Enter-only activation for custom `role=button` controls
(Space stays Play/Pause); per-tab `sessionStorage` relay of the selected Track and
each Track's active Output version across an Interface-language reload, with the
rebuilt page restoring focus to the Settings opener after applying that state;
removal of unrequested Separation/Render toasts; and shared copy-formatting and
Job-presentation helpers. These changes are covered by unit and UI tests, not by
a new packaged Linux Bundle, Orca, Windows Portable, or NVDA pass. The Linux
speech follow-up below later builds a new packaged Linux Bundle for its automated
AT-SPI/Orca probe; the post-pass delta has not had a human Orca, Windows
Portable, or NVDA pass.

Follow-ups filed from the verification pass:

- [#225](https://github.com/alexmarincu/stemforge/issues/225) — focus was dropped to
  the document body after state-changing controls rebuilt their subtree (Mixer
  toggle, Mute/Solo, gain sliders after one arrow, Speed presets, semitone stepper,
  Output version tabs, transport Play, Export sheet format/Normalize, refusal
  rebuild), after closing the YouTube modal, cancelling a native file dialog,
  confirming Remove, and after the Interface language reload (which also lost the
  selected Track and workspace view). The branch tip addresses those focus-loss and
  reload-state cases as described above, covered by unit and UI tests; the packaged
  Bundles have not been re-verified with it.
- [#226](https://github.com/alexmarincu/stemforge/issues/226) — Linux speech gaps
  on WebKitGTK 2.54.4 + Orca 51.2: polite live regions and `role=alert` toasts are
  not spoken (WebKitGTK emits no text-changed events; Orca's presenter ignores
  children-changed); dialog open reads the whole dialog text and aria-hidden
  Material icon ligatures; the original Romanian note was corrected on a later
  language probe: WebKitGTK exposes `locale=ro` and text attribute `language:ro`,
  and Orca switches text content to Romanian, while buttons and UI-element names
  stay `en-us` because Orca's `auto-language-switching-ui` defaults off. The
  ARIA/DOM contract is present; the Windows NVDA pass shows WebView2 announces
  both. The Linux speech follow-up below records the app-side fixes and the
  Linux-only native announcement bridge (ADR-0030).
- The QSelect selected value in Settings inherits Quasar's dark-mode white (17.62:1
  on `--panel`, passes AA) rather than `--text`; noted here as an off-palette pair
  for a cosmetic follow-up if a token pass touches Quasar fields.

## Linux speech follow-up

This follow-up addresses the Linux-only speech gaps recorded as **Platform (#226)**
above and corrects the Interface-language finding. It is app-side DOM/UX work plus
a Linux-only native-window announcement bridge (ADR-0030). Verification is
automated only: the operator did not listen, and no human-listening confirmation
is claimed.

### Changes

- The Job status text node itself (`job-status`) now carries
  `role=status aria-live=polite aria-atomic=true` and `sf-sr-only`; the extra
  wrapper was removed so live text updates land on the announced element.
- Every modal built through `titled_dialog()` uses `dialog_heading()` (`h2`,
  `tabindex=-1`, `data-autofocus`); `FOCUS_PRESERVATION_JS` focuses the marked
  heading, or the first focusable control when a dialog has no heading.
- `ICON_LIGATURE_JS` runs page-wide and observes later mutations: each Quasar
  Material icon's ligature moves to `data-sf-icon` and its DOM text is cleared;
  the stylesheet paints it with `::before { content: attr(data-sf-icon) }`, which
  WebKitGTK does not expose in the parent's Text interface. Dynamic dialogs and
  toasts are covered by the observer.
- `integration/linux_speech.py` runs only in the native Linux window. The UI
  process sends visible message text and politeness over an abstract Unix
  datagram socket; a receiver installed through `app.native.start_args["func"]`
  in the pywebview GTK window process emits `AtkObject::notification` on the GTK
  main loop (`object:announcement` in AT-SPI), which Orca presents. Every existing
  dynamic live surface announces through it: Job status (polite), toasts
  (assertive), and inline `role=status` (polite) / `role=alert` (assertive)
  updates. ARIA stays canonical; browser mode and Windows keep only ARIA, and a
  missing receiver, socket, GTK, ATK, or send failure falls back to the live
  region. Re-rendered error surfaces pass their failure identity to the shared
  `AnnouncementLatch`, which keeps polling and unrelated rebuilds from repeating
  speech; a new attempt clears the latch so a retry failure speaks again.
- L1 correction: WebKitGTK exposes `locale=ro` and the text attribute
  `language=ro`; Orca switches Romanian text content to the Romanian voice while
  buttons and UI-element names stay `en-us` because Orca's
  `auto-language-switching-ui` defaults off. No app-side language workaround is
  added.

### Automated probe

- Date: 2026-12-19. Operator: agent (no human listening pass).
- Host: the same Archcraft rolling host, WebKitGTK 2.54.4-1, GTK 3.24.52-2,
  Orca 51.2-1, speech-dispatcher 0.12.1-3, under Xvfb `:98` 1280x900x24.
- Build: `StemForge-0.4.0-linux-x86_64` built from the `fix/226-linux-speech`
  working tree on base `8bb18fe` with
  `bash packaging/linux/build.sh --bundle-only --skip-host-abi`; PyInstaller
  6.22.3, 1,105,799,145 B of the 1,150,000,000 B budget. The Bundle verifier
  passed every gate except the intentionally skipped host ABI floor (the vendor
  Rubber Band binaries target this host, as in the original pass).
- Probe home: a fresh `STEMFORGE_HOME` seeded through the production
  `WorkspaceService` and `ArtifactStore` with a synthetic 20 s Track, one
  Separation, one `+3` semitone / `90%` Speed Render, a Recent entry, and a
  Restore record. Orca ran with a clean temporary `XDG_CONFIG_HOME` and wrote its
  debug log; `pyatspi` drove the page and read the focused accessible.
- Launch: `env -u NO_AT_BRIDGE DISPLAY=:98 LIBGL_ALWAYS_SOFTWARE=1` with the
  Bundle's `run.sh`. The shell environment had `NO_AT_BRIDGE=1` set, so the
  bridge variable was removed explicitly.
- Steps: Restore selected; open Settings; open Diagnostics and click Copy;
  dismiss Diagnostics; click Clear cached audio (toast); close Settings; Raise by
  one semitone and Render (Job status, stage, and the seeded render's inline
  `role=alert` failure); close the window and check the process exits.
- Evidence source: Orca debug log lines with `object:announcement` events and
  `SPEECH OUTPUT` blocks, plus `pyatspi` focus inspection.

| Surface | Observed | Status |
| --- | --- | --- |
| Dialog initial focus (R1, G8, G10) | AT-SPI focus after open is the dialog's `h2` heading for Restore, Settings, and Diagnostics (`heading` with the title); Orca logs the heading focus (`heading 2`). See Limits for Orca's new-ancestor content note. | Pass (focus) |
| Material icon ligatures (R1, G8, A1) | The Orca debug log contains no Material icon ligature tokens such as `music_note`, `movie`, `arrow_drop_down`, `smart_display`, or `play_arrow`; the icon script clears DOM text and CSS generated content stays out of WebKitGTK's Text interface. | Pass |
| Job status (G7) | `object:announcement` detail1=1 (polite) `Job started: Rendering · Processing` (the first observed stage is part of the start); Orca `SPEECH OUTPUT` matches; no tick announcement. | Pass (automated) |
| Toast (E3, E4, E5) | `object:announcement` detail1=2 (assertive) `Cleared 0.0 MB of cached audio. Live tracks are kept.`; Orca `SPEECH OUTPUT` matches. | Pass (automated) |
| Inline status (G10) | Diagnostics Copy produced `object:announcement` detail1=1 `Copied.`; Orca `SPEECH OUTPUT` is `Copied.`. | Pass (automated) |
| Inline alert (G9, I2; Render failure) | The seeded invalid Render produced the card's `role=alert`; `object:announcement` detail1=2 carried the visible headline/action sentence and Orca spoke it. | Pass (automated) |
| Window close | Closing the native window ended the window process within the timeout with the receiver thread installed. | Pass (automated) |
| L1 (corrected) | Earlier language probe: WebKitGTK exposed `locale=ro` and text attribute `language:ro`; Romanian heading spoke with speech-dispatcher language `ro`; button names stayed `en-us` with `auto-language-switching-ui` at its default off. | Pass with corrected note |

No human listening was performed; the evidence is the mechanical AT-SPI event
and Orca debug-log record on the probe host.

## Results — Windows (Portable build `StemForge-0.3.1-win64-portable`, NVDA 2026.3.2)

The operator ran the boot session with `Prepare-NVDA.cmd` + `Start-Pass.cmd` on the
shared drive and filled `Windows-Results.txt`; `nvda-a11y.log` (497 KB, 1,288 spoken
utterances) is the corroboration log. Operator sign-off: **alex / 18.12.2026**.

These rows record the Portable build with app code `7a81c36`; the branch-tip
post-pass changes listed under **Findings** were not part of this pass.

| ID | Observed | Status |
| --- | --- | --- |
| G1 | Operator: **ok** — landmarks and headings announced. | Pass |
| G2 | Operator: **ok** — focus order matched the visual layout. | Pass |
| G3 | Operator: **ok** — visible focus on every control. | Pass |
| G4 | Operator: **ok** — pressed and checked states, and missing/off row state, read out. | Pass |
| G5 | Operator: **ok** — Keyboard shortcuts switch removes hints and `aria-keyshortcuts`, then restores them. | Pass |
| G6 | Operator: **ok** — reduced motion suppressed transitions while controls updated. | Pass |
| G7 | Operator: **ok** — Job announcements. The NVDA log records the polite status region speaking `Job started: Importing` (line 3702), confirming WebView2 announces live regions on this stack. | Pass |
| R1 | Operator: **ok** (Restore modal, focus cycle, checkbox toggles, Escape, Restore selected). The log shows the Restore dialog in Romanian during the language phase and the full dialog announcement. | Pass |
| I1 | Operator: **ok** — imported `Clip30.wav` through the native dialog. | Pass |
| I2 | Operator: **ok** — YouTube modal and invalid-link feedback spoken. | Pass |
| I3 | Operator: **ok** — live YouTube import. | Pass |
| S1 | Operator: **ok** — Stems surface. | Pass |
| S2 | Operator: **ok** — Fine-tuned model gate. | Pass |
| S3 | Operator: **ok** — real Standard Separation on `Clip30` from the staged weights. | Pass |
| V1 | Operator: **ok** — play/pause. | Pass |
| V2 | Operator: **ok** — seek slider. | Pass |
| V3 | Operator: **ok** — A/B and disabled reason. | Pass |
| C1 | Operator: **ok** — Section boundaries and export sheet. | Pass |
| M1 | Operator: **ok** — Mixer toggles and gain sliders. | Pass |
| T1 | Operator: **ok** — stepper, Speed, Render. | Pass |
| E1 | Operator: **ok** — version tabs. | Pass |
| E2 | Operator: **ok** — Export sheet controls. | Pass |
| E3 | Operator: **ok** — single Export completion toast. | Pass |
| E4 | Operator: **ok** — refused `.wav` warning. | Pass |
| E5 | Operator: **ok** — batch Export all outputs. | Pass |
| G8 | Operator: **ok** — Settings dialog trap and focus return. | Pass |
| G9 | Operator: **ok** — Settings switches, language, and template error. | Pass |
| G10 | Operator: **ok** — Diagnostics Copy "Copied." spoken. | Pass |
| A1 | Operator: **ok** — About dialog. | Pass |
| K1 | Operator: **ok** — Shortcuts dialog. | Pass |
| X1 | Operator: **ok** — Remove confirmation. | Pass |
| L1 | Operator: **partial**. NVDA switched to a Romanian voice for Romanian catalogue strings (`LangChangeCommand ('ro')` on Restore, Settings, rail strings; 35 occurrences in the log) and rendered diacritics, but some strings/role words stayed in the English voice (`en_US`), e.g. `StemForge`, role labels, and mixed-language lines. | Pass with note |
| P6 | Operator: **ok** — the real platform reduced-motion preference reached WebView2 and suppressed motion. | Pass |

Operator notes: no missing or wrong surfaces beyond the partial Romanian voice
switching. The Windows stack did announce the status region and alerts that were
silent under Linux Orca (#226), so those gaps are platform-specific to
WebKitGTK/Orca 51.2.

## Acceptance

| Criterion | Status |
| --- | --- |
| Orca pass on the packaged Linux Bundle covers every listed surface | Met for the `afdadda` Linux Bundle (operator confirmed 2026-12-18); original announcements are platform-blocked (#226). The Linux speech follow-up adds an automated AT-SPI/Orca probe on the new packaged Bundle, with no human listening pass. Post-pass review and focus-preservation changes before that follow-up were not separately human-verified. |
| Keyboard-only traversal confirms focus visibility, order, dialog trap/return, no keyboard trap | Partially met at verification: dialogs trap and return focus, while focus-loss cases were filed as #225. The branch tip addresses the #225 focus-loss and reload-state cases in source, with automated unit and UI tests only; it is not re-verified in the packaged Bundle or Windows NVDA pass. |
| Every shipped text pair measured and clears AA or is a documented exception | Met for text pairs after fixes; no exceptions remain; non-text contrast is out of scope |
| NVDA on Windows when a host is available | Met for Portable build run 50264786985 (`7a81c36` app code): Windows 10 23H2, WebView2 159.0.4402.55, NVDA 2026.3.2 portable; all scenarios ok, Romanian voice partial. Branch-tip post-pass changes were not re-verified. |
| Small findings fixed in place; structural findings filed with reason | Met for verification pass: eight fixes in `afdadda`; #225 and #226 filed. Post-pass and Linux speech follow-up fixes are automated-tested (and the follow-up is mechanically probed) only. |
| Record names build, OS, tool/version, scenarios, expected/observed | Met for the recorded builds and the Linux speech follow-up probe; no human listening is claimed for the follow-up. |
| No screenshot asset committed | Met |
| Domain docs consulted comment before close | Post on close (see Domain docs section) |

## Decision

The recorded human passes verify the Linux Bundle at `afdadda` and the Windows
Portable build from run 50264786985 (`4f7a24f`, app code `7a81c36` plus the WebView2
bootstrapper pin refresh). The page's ARIA/DOM contracts hold on those builds; the
contrast matrix is pinned by unit test; the Linux-only speech gaps (#226) remain a
platform follow-up and the focus-preservation gaps (#225) were implemented on the
branch tip after the recorded passes. The branch tip
differs from those builds by the post-pass review follow-up listed under **Findings**,
which is covered by automated tests. The Linux speech follow-up below adds a new
packaged Linux Bundle and an automated AT-SPI/Orca probe (no human listening) for
the speech fixes; no new human Orca, Windows Portable, or NVDA pass was run for
either delta. The WebView2 pin refresh is carried as PR
[#227](https://github.com/alexmarincu/stemforge/pull/227) on
`ci/windows-webview2-pin-222` rather than the accessibility branch so the
accessibility PR stays scoped (the Windows workflow fails closed on the rotated
Microsoft download until #227 merges). The original page-wide pass needed no ADR;
the Linux speech follow-up changes the native-window announcement path and
records ADR-0030. That follow-up was verified mechanically only: its packaged
Linux Bundle probe confirms AT-SPI `object:announcement` events and Orca debug
speech output for the bridge surfaces, heading focus, and icon cleanup; it makes
no human-listening claim and does not change the Windows Portable evidence.

## Limits

- One Linux host (Archcraft, WebKitGTK 2.54.4, Orca 51.2, eSpeak NG) and one
  Windows host (Windows 10 23H2, WebView2 159.0.4402.55, NVDA 2026.3.2); no other
  screen-reader versions or desktop environments.
- The Orca and NVDA passes cover the `afdadda` Linux Bundle and `7a81c36` Windows app
  code (Portable build from run 50264786985). The Linux speech follow-up was
  probed automatically on its new packaged Bundle (see above); the Windows
  Portable and NVDA evidence was not re-run for the follow-up, and the post-pass
  branch-tip changes remain excluded from the original human gates.
- Text-only contrast; non-text contrast (focus rings, dots, borders) and transient
  hover/focus overlays are not measured. Warning and positive toasts were sampled
  live; negative/info toast colours were verified by token matrix rather than a
  live failure trigger.
- The probe media are synthetic tones; intelligibility of a real music track is not
  judged. Stem/Mixer playback was not individually played in the automated pass;
  Master Preview playback and `<audio>` state were verified.
- Native host dialogs (GTK Open/Save) are operated by the host, not the page's ARIA;
  their explicit focus return is implemented and covered by headless tests, not
  re-verified on a packaged Bundle.
- Job cancellation and model download/install progress were not exercised in the
  original listening pass; the follow-up's automated probe covers Job start,
  stage, toast, inline status, and inline alert bridge events but not those two
  flows.
- The Linux speech follow-up is automated only: no human listened to the new
  Bundle, so intelligibility of the speech output on real hardware is not
  independently confirmed; the record rests on AT-SPI events and Orca debug log.
- Orca 51.2 still includes a modal's descendant text as new-ancestor context when
  focus enters the dialog from outside (measured for Settings at 1,813 characters
  and for Restore); the initial focus now lands on the dialog heading and the
  heading is announced, but Orca's whole-dialog ancestor read is a remaining
  Orca behaviour not removed by app-side focus order.
- Native Linux announcements use Orca's active/default voice because
  `AtkObject::notification` carries no language; Romanian bridge announcements
  therefore use the English voice, while DOM text content continues to switch to
  Romanian (L1).
- The local follow-up Bundle used `--skip-host-abi` for the same host-targeted
  vendor Rubber Band reason as the original pass; the CI 22.04 Bundle was not
  downloaded for the probe. The CI Linux Bundle and Windows NVDA evidence were
  not re-run for the follow-up.
- The Linux human listening confirmation and the Windows NVDA boot session were
  both made on 2026-12-18. The Linux operator heard text but not the inline error
  (matching #226); the Windows operator marked every scenario ok except partial
  Romanian voice switching. Windows evidence is the operator's signed results file
  and NVDA log, not a second recorded audio session.

## Domain docs

- **Glossary:** Accessibility (the contract verified); Bundle; Portable build (Windows
  ZIP); Track, Stem, Separation, Preview, Section, Mixer, Render, Export, Job,
  Restore, Diagnostics report, Interface language, Keyboard shortcut, Model weights,
  Degraded mode (not triggered). The Linux speech follow-up touches Accessibility,
  Job, Interface language, Bundle, and Track/Separation/Render (the probe home).
  Copy pass: no "a11y" in user-visible copy; terms follow the glossary (Separation,
  Stems, Render, Export, Section, Interface language); the follow-up changes no
  user-visible copy.
- **ADRs consulted:** ADR-0011 (thin Linux wrapper, host GTK/WebKit/GStreamer — the
  GStreamer runtime-hook fix), ADR-0014 (comments state their reason), ADR-0018 (one
  locale catalogue), ADR-0019 (Settings/About dialogs), ADR-0027 (keyboard shortcuts
  claim keys before browser defaults), ADR-0028 (Restore offer), ADR-0009 (weights
  downloaded not bundled), ADR-0006 (cache outlives workspace), ADR-0021 (Separation
  model provenance), ADR-0030 (Linux native announcements use an ATK bridge).
