# Keyboard shortcuts: claiming keys, focus ownership, and the off switch

This is the in-tree verification record for the Keyboard shortcut layer specified in
[#135](https://github.com/alexmarincu/warblekit/issues/135), decided in
[ADR-0027](../adr/0027-keyboard-shortcuts-claim-keys-before-browser-defaults.md), and
described in [Keyboard shortcuts](../design/04.08-keyboard-shortcuts.md). The headless UI
suite sends the same dispatcher payloads the listener produces, but it cannot deliver real
key events, so it cannot show that the document listener claims Space before the workspace
scrolls, that a focused button still sends Space to the transport while Enter activates
the button, or that a focused text field, slider, Section handle, or open dialog keeps its
own keys. This record answers four questions:

1. Does the key-claiming layer follow focus ownership on the real WebKitGTK key path?
2. Do the Outputs, A/B, and Mixer shortcuts follow the visible controls and the Selected
   Stem?
3. Does the off switch remove the hints and `aria-keyshortcuts` without removing the map?
4. What is the exact Windows WebView2 release gate?

The probe harness is not committed: it is a local probe home, a WebKit remote-inspector
driver, and real X key events through `xdotool`. This record is the evidence, not a
benchmark suite.

## Host

| Item | Value |
| --- | --- |
| System | Arch Linux, kernel `7.3.6-arch1-2`, x86_64 |
| Display | Xvfb `:99`, 1440x900x24, X11; `xdpyinfo` 11.0 |
| WebKitGTK | 2.54.4 |
| pywebview | 6.2.1; GStreamer/PipeWire host stack |
| Python | 3.14.6 |
| NiceGUI | 4.0.0 |
| pytest | 9.2.0 |
| Audio | PipeWire 1.6.12, PulseAudio-compatible server 15.0.0 |
| Browser mode | Brave 158.1.100.62 (Chromium), page viewport 2526x1201 |
| Tools | `xdotool`, `setxkbmap` |
| App home | fresh `WARBLEKIT_HOME=/tmp/opencode/sf-shortcuts-193/home` |

## Probe home

The Track is `Song.wav`: 60 s, 44.1 kHz stereo, 440 Hz tone, imported with
`warblekit --import` (source `8be7275…d799`). Three real Render sets were committed
through the production `ArtifactStore`, not fake service state, each with real 30 s MP3
previews and WAV masters:

| Manifest | Scope | Pitch | Speed | Contents |
| --- | --- | --- | --- | --- |
| `verify-master3` | Original | +3 semitones | 100% | Master |
| `verify-stems4` | Stems | +1 semitone | 100% | Four Stems plus Instrumental |
| `verify-stems6` | Stems | +1 semitone | 100% | Six Stems plus Instrumental |

No Separation set was made. The Mixer came from the two Stems Render sets, so the checks
did not need the Demucs weights or a Separation run.

## Procedure

### Native WebKitGTK

Xvfb ran `:99` at 1440x900x24. The app ran at `bcd7e84` in its real native WebKitGTK
window with the software GL path and the inspector server enabled:

```sh
DISPLAY=:99 LIBGL_ALWAYS_SOFTWARE=1 \
WEBKIT_INSPECTOR_HTTP_SERVER=127.0.0.1:9223 \
WARBLEKIT_HOME=/tmp/opencode/sf-shortcuts-193/home \
uv run warblekit
```

The inspector exposed the page at `ws://127.0.0.1:9223/socket/1/1/WebPage`.
`Runtime.evaluate`, wrapped in `Target.sendMessageToTarget`, read the page's own state:
the scroll offset, `paused`, `currentTime`, the dialog's `getClientRects()`, the selection
class, the ARIA attributes, and the click counter on `.sf-shortcut-signal`. It also
installed the capture listener that reported `defaultPrevented` for the first check. The
settings document was read from disk.

Keys went to the native window as real X events with `xdotool`; each named control was
focused before its key. The text-field check used `xdotool type` to enter
`a b m s 1 2 ?`; the keypad check sent `KP_2` with `xdotool key`; the repeat checks held
the key down for 1.0–1.2 s. The layout checks used `setxkbmap`.

### Browser mode

The same code and probe home ran with `WARBLEKIT_BROWSER=1` and served the page at
`http://127.0.0.1:8080`:

```sh
WARBLEKIT_BROWSER=1 WARBLEKIT_HOME=/tmp/opencode/sf-shortcuts-193/home \
uv run warblekit
```

Brave 158.1.100.62 opened the page at a 2526x1201 viewport. The probe drove the real page
with real key events through Brave; the browser-mode table is a subset of the native
checks, not a second full matrix.

## Results

The native checks below ran on the code at `bcd7e84`. The values are the page's own state
as read through the inspector; the off-switch sentence is the page's copy.

### Transport and focus ownership

| Check | Result |
| --- | --- |
| Space over the workspace | `.sf-scroll` had a 264 px scroll range. Scrolled to 100 px; Space left the offset at 100 px and changed audio `paused` true → false. A probe-installed `keydown` capture listener reported `defaultPrevented: true`. |
| Space over a focused button | Focused the footer Settings button. Space left Settings closed (`getClientRects()` 0) and changed audio `paused` true → false. Before the capture-phase fix the same check opened Settings; the fix was re-verified on the tested tree. |
| Enter on a focused button | With the same Settings button focused, Return opened Settings (`getClientRects()` > 0) and did not change playback. |
| Text field | Opened the YouTube dialog, focused its URL field, and typed `a b m s 1 2 ?`; the field value became exactly `a b m s 1 2 ?`, and audio stayed paused at 7.2 s. |
| Seek range | Focused `.sf-waveform-hit`; ArrowRight moved `currentTime` 7.092629 → 7.2 s on the range's 0.1 s step and did not start playback. |
| Section field | Focused the In field; ArrowRight set `0:00.010` and auto-set Out to `0:30.000`; audio stayed at 7.2 s. |
| Section handle | Focused the In handle; ArrowRight stepped `0:00.010` → `0:00.020`, then Shift+ArrowRight stepped to `0:00.120`; audio stayed at 7.2 s. |
| Mixer gain slider | Focused the first `.q-slider__track-container`; ArrowRight changed the readout `0.0 dB` → `+0.5 dB`; audio stayed at 7.2 s. |

### Dialogs and discoverability

| Check | Result |
| --- | --- |
| Settings dialog | Settings visible with audio paused; Space left `paused` true. |
| Export sheet | Export sheet visible with audio playing; Space left `paused` false; Escape closed the sheet. |
| `?` dialog toggle | `?` opened `.sf-shortcuts` (visible); Space inside it left playback unchanged; `?` closed it; reopening then Escape closed it. `Shift+/` on the X `us` layout produced the character `/`, not `?`, so the probe sent `?` directly; the listener matches `event.key`. |
| Dialog groups and key caps | Groups appeared in the order `TRANSPORT`, `OUTPUTS`, `MIXER`, `HELP`; 9 rows; caps were `Space`, `←`, `→`, `Shift+←`, `Shift+→`, `A`, `B`, `1–9`, `M`, `S`, `?`. |
| Footer icon | The keyboard-icon button had `aria-label="Keyboard shortcuts"` and `aria-keyshortcuts="?"` while shortcuts were on; clicking it opened the same dialog. |
| Off switch | Settings → Behaviour off set `.sf-shortcut-state[data-enabled]` false, changed the `[aria-keyshortcuts]` count 23 → 0, and removed the footer icon's `aria-keyshortcuts`; Space left `paused` true. The footer icon still opened the dialog, which showed `Keyboard shortcuts are off. Turn them on in Settings → Behaviour.` and all 9 rows. Toggling on restored `data-enabled=true`, the ARIA, and Space. |

### Outputs

| Check | Result |
| --- | --- |
| Digits, collapsed Stems Render set | In `verify-stems4`, the collapsed rows were Vocals and Instrumental. Digit 2 played `instrumental_preview.mp3`; digit 2 again left it playing. |
| Digits, expanded Stems Render set | The expanded rows were Vocals, Instrumental, Drums, Bass, Other. Digit 3 played `drums_preview.mp3`. |
| Numeric keypad (Num Lock off) | With the X server's Num Lock off (`xset q` read `Num Lock: off`), `xdotool key KP_2` produced a keydown with `key="2"` and `code="Numpad2"`, `defaultPrevented=true`, and played the second visible row, `instrumental_preview.mp3`. |
| Master Render, position 1 | `verify-master3` showed one row, Master. The version switch had already loaded it, so digit 1 was the documented idempotent no-op; digit 2 had no row and was a no-op. |

The live keypad check ran with Num Lock off on the X server, and WebKitGTK still
reported `key="2"` / `code="Numpad2"`, so the shortcut followed the reported character
and played the second visible row. The listener's `NumpadN` code fallback is gated on
`event.getModifierState('NumLock')`; a platform that reports End, PageDown, or another
navigation key with Num Lock off leaves those keys native. The End/PageDown path is
covered by the listener unit test, not observed on this host.

### A/B

| Check | Result |
| --- | --- |
| A no-op on the active side | With Section In at `0:05.000`, A on the active Original left it at `0:05.000`. |
| B no-op on the active side | B on the active `verify-stems6` left Section In at `0:08.000`. |
| A/B switch | From Original, B selected the newest 100% Render, `verify-stems6`; the Section fields cleared and the Mixer source was off. |

### Mixer and the Selected Stem

| Check | Result |
| --- | --- |
| Default Selected Stem | `verify-stems4` had Vocals selected by default; its row carried `is-selected`. |
| Output play selects the Stem | Digit 3 played Drums and moved the selection Vocals → Drums. Playing Instrumental left the selection unchanged. |
| M/S mutual exclusion and refresh survival | S soloed Drums; Space, then M, left Drums selected with `muted` true and `soloed` false. |
| M/S with the Mixer source off | The Mixer source was never enabled for these checks; M/S still changed the stored state and the card classes. |
| Click and focus select a row | Clicking the Drums row selected it. Focusing the existing M/S button or gain slider was caught by the row's `focusin` handler; no extra tab stop was added. |
| Version change keeps an existing role | Selected Drums in `verify-stems6`, then switched to `verify-stems4`: Drums stayed selected. |
| Version change falls back for a missing role | Selected Piano in `verify-stems6` (not present in `verify-stems4`), then switched to stems4: Vocals was selected. Switching back to stems6 kept Vocals. |

### Repeat policy

| Check | Result |
| --- | --- |
| Held ArrowRight | A click counter on `.sf-shortcut-signal` saw 6 dispatches in 1.2 s while Right was held; X auto-repeat was about 5/s and the listener cap is 10/s. |
| Held Space, digit, and M | Space held 1.2 s produced 1 dispatch; digit 1 held 1.0 s produced 1; M held 1.0 s produced 1. |

### Layouts and settings

| Check | Result |
| --- | --- |
| `?` on the Romanian layout | `setxkbmap -layout ro` put `?` on keycode 61 (Shift+slash); the character `?` opened the dialog. The layout was reset to `us` afterwards. |
| Dvorak letters | `setxkbmap -layout us -variant dvorak`; keysym `s` is physical keycode 47 (QWERTY `;`) and soloed Vocals. The listener followed the labelled letter, not the physical key. |
| Settings round-trip | `config/settings.json` under the probe home held `"keyboard_shortcuts": true`; the off/on run wrote `false` and back to `true`. |

## Browser mode

The same code and probe home ran with `WARBLEKIT_BROWSER=1` at
`http://127.0.0.1:8080`, driven in Brave 158.1.100.62 through real browser key events.

| Check | Result |
| --- | --- |
| One player and listener state | Exactly one `<audio>`; `.sf-shortcut-state[data-enabled]` was `true`. |
| Space over the workspace | Audio `paused` true → false; `window.scrollY` stayed 0. The browser window was taller than the workspace, so no scroll range existed; the native run covered the scroll case. |
| Space over a focused button | Focused the Settings button; Space changed `paused` true → false and left Settings invisible (`getClientRects()` 0). Enter then opened Settings. This re-confirmed the capture-phase fix in Chromium. |
| `?` dialog | `?` opened the dialog with `TRANSPORT`, `OUTPUTS`, `MIXER`, `HELP`, the same 9 rows and caps; Escape closed it. The browser driver's `Shift+/` emitted key `/` with Shift, not `?`, so the probe pressed `?`; the listener matches `event.key`. |
| Off switch | Settings → Behaviour off set `data-enabled=false`, removed every `[aria-keyshortcuts]` and the footer icon's ARIA, and kept the footer icon and the 9-row off-note dialog. |
| Digits | In `verify-stems4`, digit 2 played `instrumental_preview.mp3`; a second press did not pause it. |
| M/S and mutual exclusion | M muted the selected Vocals and cleared Solo; S then soloed Vocals and cleared Mute. |

The browser-mode scroll check is a no-scroll assertion without a scroll range:
`window.scrollY` did not change on a page that had nowhere to scroll. It does not repeat
the native test, which held a 264 px scroll range at 100 px.

## Acceptance

| Criterion | Status |
| --- | --- |
| A verification record exists with the checks, the host, and the result for each. | Met by this record. |
| Linux WebKitGTK and browser mode are run and recorded. | Met. The native checks and the browser-mode subset are recorded above. |
| Windows WebView2 is recorded as a release gate with the exact checks to repeat. | Met by the procedure and gate below; no Windows host was available, so no WebView2 result is claimed. |
| The record links ADR 0027 and the spec. | Met: ADR-0027 and [#135](https://github.com/alexmarincu/warblekit/issues/135) are linked above. |

## Windows WebView2 release-blocking procedure

No Windows host was available. The release that claims the Keyboard shortcut layer must
repeat these checks on Windows 10 22H2 or Windows 11 x64 with the shipped WebView2
Evergreen Runtime, using the same probe home and manifest shapes. Record the Windows
build, the app version, the WebView2 Runtime version, the audio device, and the driver
with the result. Pass/fail is per check; a failure is release-blocking for the shortcut
claim.

1. Space over the workspace does not scroll; Space over a focused footer button toggles
   playback rather than opening that button; Enter still activates it.
2. Type `a b m s 1 2 ?` into the YouTube URL field; the value is unchanged and playback
   does not move.
3. Focus the seek range, a Section field, a Section handle, and a Mixer gain slider;
   arrows keep their native steps and do not seek.
4. Settings, About, the Export sheet and the YouTube modal make transport keys inert;
   `?` opens/toggles the Keyboard shortcuts dialog and Escape closes it.
5. Digits 1–9 follow the visible Output rows with the number row and the keypad with
   Num Lock on and off. A keypad key must play only when the platform reports the digit
   character; End/PageDown must stay native. A repeated digit does not pause.
6. A and B select the two sides; the active side and a missing 100% Render are no-ops;
   switching still stops the Mixer and clears the Section.
7. M and S act on the Selected Stem with and without the Mixer source on; selection
   survives Space and a Mute refresh.
8. `?` works with the Romanian keyboard layout and A/B/M/S follow the labelled letters on
   a non-QWERTY layout.
9. Settings → Behaviour off removes every shortcut, hint and `aria-keyshortcuts`; the
   footer icon and the off-note dialog remain; on restores them.
10. No console errors and exactly one `<audio>` after the run.

## Limits

- The Linux run used Xvfb, not a physical monitor. WebKitGTK, pywebview, the
  GStreamer/WebKit media path, and the X key events are real, but no acoustic check was
  performed; the evidence is page and player state, not sound.
- The probe home used real committed Render manifests, but their 30 s masters and MP3
  previews are generated tones, not a Demucs Separation. The two Stems Render sets
  supplied the Mixer. The checks are about key claiming, focus ownership, dispatch, and
  visible state, not the product's audible output.
- No Windows host was available. Brave (Chromium) is not WebView2; the gate above is the
  only WebView2 path, and no WebView2 result is claimed.
- The browser window was taller than the workspace, so the browser-mode Space check had
  no scroll range. `window.scrollY` stayed 0 on a page that could not scroll; the native
  run covered Space against a 264 px range.
- The dialog transition made `getBoundingClientRect()` 0 at the first frame. All dialog
  visibility, row, and group reads were taken after the transition settled.
- The YouTube dialog was exercised through its URL field, not with a transport key over
  the dialog's non-field chrome, and About was not opened separately. Settings and About
  use the dialog host from ADR-0019; the Windows gate covers Settings, About, the Export
  sheet, and the YouTube modal.
- The master Render's position 1 was observed only as the documented idempotent no-op
  because the version switch had already loaded the row. The Stems Render sets covered
  selecting a different row with digits.
- The browser-mode table is a subset of the native matrix: it covers one player, Space,
  the focused button, `?`, the off switch, digits, and M/S. A/B, the Section controls,
  seek, version changes, repeat, layouts, and the settings round-trip were native-only.
