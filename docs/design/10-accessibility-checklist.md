# 10. Accessibility checklist

[Design index](../../DESIGN.md)

Check every new or changed control against this list before merge. Every control owns its names,
roles, states, focus behaviour, and announcements; this list is a review gate, not a later sweep.

- [ ] **Names.** Every control has an accessible name: visible text, a `<label>`, or `aria_label()`
  with catalogue copy. Icon-only controls name their action. Every dialog is built through
  `titled_dialog()` so its visible title is also its accessible name.
- [ ] **Roles and states.** Use the native element where one exists. A clickable `div` carries
  `role=button`, `tabindex=0`, and Enter activation through `button_key_handler()`. Toggles
  expose `aria-pressed` from the same value that paints `is-active`; sliders expose
  `aria-valuemin`, `aria-valuemax`, `aria-valuenow`, and `aria-valuetext`. The Job status region is
  `role=status` with `aria-live=polite` and `aria-atomic=true`; an outcome that reports only inline
  uses `role=alert` on its notice.
- [ ] **Focus order and visibility.** DOM order follows the visual layout, and a dialog owns focus
  while it is open. Closing a dialog returns focus to its opener; a control whose subtree rebuilds
  keeps focus through `focus_key()` and the shared focus script. Focus is always visible: the 2 px
  `accent` outline, the button fill, the waveform and handle rings, and a remove control revealed
  by `:focus-within`. No control is reachable only by pointer.
- [ ] **Keyboard operation.** Every action works with the keyboard alone. A text field, slider,
  Section handle, or open dialog owns its keys; the shortcut map yields to them and stays
  off-switchable. Escape closes a dialog, and a repeated key does not toggle a control.
- [ ] **Contrast.** Text clears WCAG AA at its shipped size: 4.5:1 for normal text and 3:1 for
  large or bold text. Colour never carries state alone; pair it with a label, value, or action.
  Check every token pair on the surface it lands on, including `muted`, `dim`, and the state
  colours.
- [ ] **Announcements.** A Job start and each stage change speak once through the polite status
  region; a stage already present at the first poll is part of the start announcement. Percentage
  ticks, details, and per-item counter changes inside one stage stay silent. Completion, failure,
  and cancellation speak once through the alert toast, or through the card's alert notice when the
  flow reports only in place, never twice.
- [ ] **Reduced motion.** With `prefers-reduced-motion: reduce`, the waveform playhead and
  played-edge transitions and dialog and overlay transitions are suppressed. Focus and ripple
  feedback remain, and the playhead, played edge, progress, and dialogs still update.
- [ ] **Tests.** A UI test pins the visible behaviour or marker; a unit test pins any catalogue key,
  token pair, or stylesheet rule the control depends on. `scripts/check.sh` passes.
- [ ] **No unreferenced asset.** A screenshot that appears only in a pull-request or issue body is
  uploaded to GitHub, never committed. Commit a screenshot only when a repository file references
  it, in an `assets/` folder inside the owning file's folder; root `assets/` holds the README
  product screenshots, which are product assets rather than change evidence. Keep one copy of a
  shared screenshot and link to it.

The page-wide pass and its evidence live in [the Accessibility verification record](../verification/accessibility.md).
