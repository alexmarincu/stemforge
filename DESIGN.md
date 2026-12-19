# StemForge Design System

The visual language of the StemForge desktop shell: the palette, the type, the component patterns,
and the layout rules an agent needs before changing `src/stemforge/ui/`. This document mirrors the
shipped language; it is not a redesign brief.

`src/stemforge/ui/theme.py` is canonical. Every value below comes from there, from `SHELL_CSS` in
`src/stemforge/ui/page.py`, or from the component that owns the pattern. If the code and this
document disagree, the code is right and this document is stale. The token-table test in
`tests/unit/test_design_doc.py` keeps the palette and geometry that a test can check from drifting.

Scope is the app shell. The README and any future marketing page have their own visual language and
are out of scope.

## 1. Visual Theme and Atmosphere

StemForge is a dark, compact, tool-like desktop application. The window is a working surface, not a
landing page: a fixed left rail holds the library and the global actions, a main pane holds the
selected Track, and a single Job bar sits at the bottom. Surfaces are near-black neutrals separated
by one-pixel lines, so the audio rows and the controls carry the hierarchy rather than decoration.

Warm amber is the only accent. It marks the action that moves the task forward, the active version
tab, the selected Track, and progress. Everything else is a neutral, a state colour, or ink on an
amber field. The accent is deliberately scarce: when two amber fills compete on one surface, neither
reads as primary.

The app is not a marketing site. There is no hero, no gradient, no glass, no playful illustration,
no oversized display type, and no light theme. The one image in the shell is the Badge, an amber
disc with four ink bars; it appears in the rail and in About.

![The StemForge Workspace after a Separation at v0.4.0: the left rail lists the demo Track and the main pane shows the transport with its Waveform strip and Section row, the Mixer card with four Stem rows, the Pitch & Speed card at 100%, and Outputs listing the Original, Vocals, and Instrumental.](docs/screenshots/workspace.png)

*The Workspace after a Separation. The rail-and-detail shell keeps the Track list, the transport,
and the Outputs card in one window; the Mixer card sits between the transport and the Pitch & Speed
card, which sits at 100%. The Waveform strip fills the width under the play control with the
Section row beneath it.*

![The Pitch & Speed card set to plus three semitones and 90% Speed, the +3 · 90% version selected with the rendered Vocals and Instrumental listed, and the transport's Waveform strip above.](docs/screenshots/pitch.png)

*A +3 semitone / 90% Speed Render, with the +3 · 90% version tab active; the Waveform strip and
Outputs follow that version. A/B is unlit because no Render set is at 100% Speed. The amber accent
appears on the active tab, the primary action, and the progress fill, nowhere else.*

## 2. Colour Palette and Roles

The palette is one custom-property block, `theme.TOKENS_CSS`. `theme.apply()` maps the same values
onto Quasar's semantic names before the shell renders, so default-coloured buttons, sliders,
progress bars, switches, and focus rings inherit the amber accent instead of Quasar's blue.

### Token reference

| Token | Value | Role |
| --- | --- | --- |
| `--bg` | `#0e1014` | Base canvas, main pane, and the read-only licence text field |
| `--rail` | `#11141a` | Left rail, rail footer, Job bar, and Export status bar |
| `--panel` | `#151920` | Cards and the transport |
| `--panel2` | `#1b2029` | Hovered and selected rows, track icon tile, playing output row |
| `--line` | `#242b36` | Standard one-pixel separator and card border |
| `--line2` | `#313b49` | Stronger outline for chips, tabs, fields, and selected rows |
| `--line-hover` | `#55647a` | Interactive outline on hover |
| `--text` | `#e6e9ef` | Primary text |
| `--muted` | `#98a2b3` | Secondary text and the resting ink of a flat control |
| `--dim` | `#7f8a9b` | Tertiary metadata and uppercase labels |
| `--accent` | `#f2a65a` | Amber: primary action, active tab, selection, and progress |
| `--accent-soft` | `rgba(242, 166, 90, 0.12)` | Tinted fill for an active control or row |
| `--accent-line` | `rgba(242, 166, 90, 0.4)` | Accent border and inset ring |
| `--accent-deep` | `#3a2c14` | Inset well inside the selected format radio |
| `--good` | `#5ec99a` | Success state, completed dot, and Export success icon |
| `--good-soft` | `rgba(94, 201, 154, 0.12)` | Success tint; no current rule consumes it |
| `--good-line` | `#2f4636` | Success border on a completed chip |
| `--bad` | `#ef7070` | Failure state and failure dot |
| `--bad-text` | `#f3a5a5` | Failure headline and inline field error |
| `--bad-action` | `#c9a6a6` | Failure action line |
| `--bad-dim` | `#a97f7f` | Failure detail, unavailable name, and failure code |
| `--bad-soft` | `rgba(239, 112, 112, 0.1)` | Failure tint; no current rule consumes it |
| `--bad-bg` | `#241617` | Inline error surface and failed Export bar |
| `--bad-line` | `#5b2c2c` | Inline error border |
| `--warn` | `#e4d3a9` | Warning, stall, stale-tab, and degraded text |
| `--warn-bg` | `#1d1a12` | Banner, stall, and degraded surface |
| `--warn-line` | `#40341d` | Warning surface border |
| `--ink` | `#1d1204` | Text and icons on amber and on state fields |
| `--well` | `#12161d` | Recessed field inside a card |
| `--radius` | `12px` | Card, transport, and drop-zone radius |
| `--mono` | `ui-monospace, SFMono-Regular, Menlo, Consolas, monospace` | Numbers, paths, codes, and licence text |
| `--control-h` | `32px` | Compact control height |
| `--control-min-w` | `44px` | Compact control minimum width |
| `--control-pad-x` | `12px` | Compact control inline padding |
| `--control-icon` | `32px` | Square icon-control box |
| `--control-primary-h` | `36px` | Primary control height |
| `--control-primary-min-w` | `120px` | Primary control minimum width |
| `--control-primary-pad-x` | `16px` | Primary control inline padding |
| `--control-font` | `11px` | Compact control label size |
| `--control-primary-font` | `12.5px` | Primary control label size |

### Surfaces

`bg` is the canvas and the main pane. `rail` frames the left edge and the two bottom bars; it is
deliberately close enough to `bg` to read as chrome rather than as another card. `panel` is the card
surface, including the transport. `panel2` is one step up from `panel`, used for a hovered or
selected row, the icon tile behind a Track, and the row that is currently playing. `well` is not a
higher step: it is the recessed field inside a card, used for the drop zone, the model gate, the
semitone readout, the A/B switch, and a format row.

### Lines and text

`line` draws standard separators and card borders. `line2` draws a control or chip outline that
needs to read as interactive without using the accent. `line-hover` is the hover outline for those
controls. Text has three levels: `text` for names and values, `muted` for secondary prose and
flat-control ink, and `dim` for metadata, uppercase labels, and fineprint. Muted and dim are not
interchangeable: use `muted` whenever the user must read the line, and reserve `dim` for support
text.

### Accent

`accent` marks the primary action, the active version tab, the selected Track's icon, the active
side of A/B, the running Job dot, and progress fills. `accent-soft` is its tinted fill for an active
state; `accent-line` is the border or inset ring around that state. `accent-deep` is the inset
inside the selected format radio, where the ring needs a dark centre.

### State colours

`good` and its `good-line` border mark completion: the check on a completed signal-path chip, the OK
track dot, and the Export success icon. The `bad` family marks failure in layers: `bad-text` for the
headline, `bad-action` for what to do next, `bad-dim` for the raw detail and an unavailable name,
`bad-bg` and `bad-line` for the surface. The `warn` family marks caution rather than failure: a
stalled Job, a version rendered from an earlier Separation, and the degraded-mode banner that
announces missing playback.

### Ink

`ink` is the near-black text and icon colour for amber and state fields: `.q-btn.bg-primary` and
`.q-btn.bg-negative` both take it, so a filled button never carries white text. It is never a
surface colour.

### Rules

- Amber is the only accent. It marks the primary action, the active tab, selection, and progress.
- `good` and `bad` are state colours, never decoration.
- Quasar's blue `primary` must never appear; `theme.apply()` replaces it before the shell renders.
- No new hex literal outside `theme.py`. If a new role is needed, add it to the token block first,
  then use the token.
- Do not lower contrast further than the shipped pairs. If a shipped pair fails WCAG AA, record it
  under Known exceptions rather than presenting it as intentional.

### Known exceptions

There are none. A disabled control's text is exempt as inactive UI (WCAG 1.4.3), so the
0.55-opacity drop zone is not recorded here. A missing or off recent row stays interactive or
informative, so it keeps full-opacity text and names its state: the title uses `muted`, the metadata
uses `bad-dim` for missing and `warn` for off, and every pair clears 4.5:1 on the rail. The row stays
a button while the Source can be retried.

## 3. Typography Rules

The body stack is `Inter, system-ui, -apple-system, "Segoe UI", sans-serif`, declared once on
`.sf-shell`. Numbers, paths, codes, and the licence text use `--mono`. There is no font loading and
no `@font-face`: the app uses whatever the host has, and Inter is a preference rather than a
dependency.

### Hierarchy

| Role | Size | Weight | Representative classes | Notes |
| --- | --- | --- | --- | --- |
| Empty-state title | 24 px | 650 | `sf-empty-title` | Only the empty state uses this size; tracking is -0.02em |
| Detail and modal title | 19 px | 650 | `sf-title` | Detail header, Settings and About dialogs, consent, and remove dialogs; tracking is -0.01em |
| Export sheet title | 18 px | 650 | `sf-export-title` | The sheet's own heading |
| Numeric display | 20 px | 650 | `sf-semi-value` | Semitone value, mono, line-height 1.15 |
| Brand name | 15 px | 650 | `sf-brand-name` | Tracking is -0.01em |
| Brand subtitle | 10.5 px | 400 | `sf-brand-sub` | Dim; the only prose under the mark |
| Section and card label | 10–10.5 px | 600 | `sf-card-title`, `sf-rail-label`, `sf-versions-label` | Uppercase, 0.08em tracking, dim |
| Record title | 12.5 px | 550–600 | `sf-track-title`, `sf-output-name`, `sf-now-title`, `sf-setting-label`, `sf-format-name` | One line with ellipsis where the row can shrink |
| Body | 12–13 px | 400 | `sf-fact`, `sf-banner`, `sf-lede` | The lede is 13 px; card facts and banner prose are 12 px |
| Metadata | 10.5–11.5 px | 400 | `sf-track-meta`, `sf-detail-meta`, `sf-separation-status`, `sf-pitch-status` | Muted or dim, depending on whether it must be read |
| Fineprint | 10 px | 400 | `sf-fineprint`, `sf-recent-meta`, `sf-level-badge` | Dim; hints, counts, and timestamps |
| Badge | 9–10 px | 400–600 | `sf-stem-badge`, `sf-ab-label`, `sf-semi-unit` | Uppercase with 0.06–0.08em tracking |
| Button | 11 px | 400–600 | `--control-font` | Compact controls; the primary control is 12.5 px and 600 |
| Numeric and progress | 10.5 px | 400 | `sf-job-pct`, `sf-transport-time`, `sf-output-duration`, `sf-gate-meta` | Mono; aligns in columns and does not jitter while playing |

### Rules

- No new font size without a pattern that already uses it. If the pattern genuinely needs a new
  size, add it to the token block first. The scale is deliberately narrow; a new size is a design
  change, not a local tweak.
- No inline `font-size` overrides on compact controls. Quasar's `size=sm` writes an inline font size
  that a stylesheet cannot override, which is why `sf-control` exists. Use the class, not the prop.
- Use weights 550, 600, and 650. Do not introduce 700 or 800; the shell is dense and heavy weights
  make rows fight each other.
- Uppercase is for labels and badges only, always with positive tracking. Never set body prose in
  uppercase.
- Use mono for anything numeric, any path, any code, and the licence text.
- No italics, no decorative text shadows, and no letter-spacing on body text.

### Outline

The page has one `h1`: the selected Track's title, or the empty state's "Import a track". Every
card title is an `h2`, and so is every dialog title (`sf-title`, `sf-export-title`). A dialog's
sections carry `sf-card-title` at `h3`, and the Separation gate is `h3` with its licence-details
label at `h4`; the Export sheet's Format, Imported file, and Mixer balance labels are `h3`, and the
Settings template-preview label is `h4`. `heading()` in `ui/semantics.py` is the only constructor;
the shell resets heading margins so the outline does not move the layout. The rail is a labelled
`aside` with labelled Tracks and Recent `nav`s, the main pane is a labelled `main`, and the
transport and Job bar are labelled regions. Toggles and A/B sides take `pressed()`; every dialog is
built through `titled_dialog()` so its visible title is also its accessible name and its title
heading takes initial focus. A control that a
server re-render replaces carries `focus_key()` so the shared focus script restores it, and closing
a dialog returns focus to the control that opened it.

## 4. Component Stylings

The shell has roughly 150 `sf-` classes. They are not a class-by-class API; they are a small set of
patterns. Reuse a pattern and copy its representative classes rather than inventing a parallel one.

### Buttons

**Anatomy.** `sf-control` owns the compact box: 32 px height and minimum height, 44 px minimum
width, 12 px inline padding, 11 px label at line-height 1. `sf-control--icon` makes a square 32 px
icon button with no padding. `sf-control--primary` makes the primary box: 36 px, 120 px minimum
width, 16 px inline padding, 12.5 px at weight 600.

**States.** The default `unelevated` button uses Quasar's `primary`, which the theme has already
turned amber, and `.q-btn.bg-primary` sets its text to `ink`. A neutral `flat` control uses `muted`
and moves to `text` on hover. The button's hover and focus fill is a non-animated `::after` overlay
at 15% of the control's current text colour on hover and 22% on keyboard focus; Quasar's button
focus helper is hidden because its opacity fade promotes a composited layer and repaints the whole
window. A keyboard-focused button also carries a 2 px `accent` outline offset by 2 px, so focus
stays visible where the fill is subtle. Other controls keep Quasar's helper. Ripple still comes
from Quasar's palette; do not remove it. The disabled state is Quasar's own opacity and pointer
behaviour, reached through `set_enabled(False)`. The active state for a tab or A/B side is the
`is-active` class for sight and `aria-pressed` or `aria-selected` for assistive technology; the two
are driven by the same selection.

**Classes.** `sf-control`, `sf-control--icon`, `sf-control--primary`; `sf-primary-button` only adds
weight 600 to the full-width rail Import button.

**Do.** Use one primary-sized action per surface. Use `sf-control--icon` for a round icon button and
`sf-control` for a labelled flat action. Use `color=negative` only for the destructive confirmation.

**Don't.** Do not add `size=sm` or a raw height to a control that has `sf-control`; the inline style
wins. Do not use a second primary-sized amber action on the same card. A compact amber Retry beside
a primary action is acceptable because it repeats the same request; a third amber control is not.

### Pills, chips, and version tabs

**Anatomy.** `sf-chip` is a status pill: inline flex, 4 px by 9 px padding, a `line2` border, a 999
px radius, and `muted` text. A chip in the signal path carries an icon, a label, and a value.
`is-done` switches the border to `good-line` and the text to `good`. `sf-version-tab` is a flat,
dense button with a pill radius; the active tab adds `accent-soft`, `accent-line`, and `accent`.
`sf-model-choice` reuses that pill for the Separation model selector, with `is-active` marking the
persisted choice. `sf-stem-badge` is the compact uppercase Artifact badge at 9 px; `sf-level-badge`
is the 10 px dim note for an adjusted presentation level.

**States.** A version tab is default, hover (Quasar's flat hover moves the text toward `text`),
active, stale, and stale-active. Stale means the Render was built from an earlier Separation: the
border turns dashed and the text `warn`. When a stale tab is also active, the accent owns the border
colour and text, and the dashed outline plus the appended label still carry the warning.

**Speed presets.** The Pitch card's seven preset percentages are 20 px fineprint
chips rather than the 32 px compact box: the row must sit under the Speed slider
without overwhelming the card. They keep the fineprint 10 px size but use
`--mono`, because every preset is a number.

**Classes.** `sf-chip`, `sf-chip-label`, `is-done`; `sf-version-tab`, `sf-tabs`, `sf-model-choice`,
`sf-model-choices`, `is-active`, `is-stale`; `sf-stem-badge`, `sf-level-badge`.

**Do.** Keep the pill vocabulary for short status nouns and version labels. Let the label carry the
state in words as well as colour.

**Don't.** Do not use `good` for an inactive chip, do not use a chip as a button, and do not mix a
version tab with a formatting-row look.

### Cards and panels

**Anatomy.** `sf-card` is the one card surface: a one-pixel `line` border, the 12 px `--radius`,
`panel` background, and 16 px padding. `sf-card-head` is the header row: flex, space-between, 12 px
gap, 10 px bottom margin. `sf-card-title` is the uppercase 10.5 px label; inside a head it loses its
own bottom margin.

**States.** Cards are static. They do not lift on hover, and no card carries a shadow: Quasar's
`q-card` shadow is reset on an `sf-card` dialog, so a dialog reads as the same flat surface as the
shell. A card's state is expressed by its contents: a notice, a progress bar, or an active row
inside it.

**Classes.** `sf-card`, `sf-card-head`, `sf-card-title`; the detail card also uses `sf-detail` for
its 18 px vertical rhythm and `sf-two-up` for a side-by-side pair.

**Do.** Use a card for a Track-level group: Pitch, Separation, Mixer, Outputs, transport. Use `well`
inside it for a field.

**Don't.** Do not nest cards, do not add elevation, and do not give a card a second background
token.

### Track rows and recent rows

**Anatomy.** `sf-track` is a 7 px-padded flex row with a 9 px gap, a transparent one-pixel border,
and an 8 px radius. The clickable `sf-track-hit` holds a 26 px icon tile, an `sf-track-main` column,
and a status `sf-dot`. The title is 12.5 px at weight 550; the metadata is 10.5 px dim. Both
ellipsis. `sf-track-remove` is opacity 0 until the row is hovered, selected, or holds keyboard
focus (`:focus-within` on the row, plus `:focus-visible` on the button). `sf-recent-row` repeats the
pattern one level smaller: `sf-recent-hit` hovers to `panel2`, the title is 11.5 px, and the
metadata is 10 px.

**States.** A track row is default, hover (`panel2`), selected (`panel2` plus a `line2` border, with
the icon tile turning `accent-soft`/`accent`). The hit is a `role=button` with a `0` tabindex, Enter
and Space activation, `aria-current` while selected, and the shared 2 px `accent` focus outline. A
recent row can be available, missing, or off. Missing and off keep full-opacity text: the title
turns `muted`, and the metadata names the state in `bad-dim` (missing) or `warn` (off). A missing
row keeps its button role and retry action, and its metadata reads **missing · retry**; a blocked
hit uses `is-disabled` with a default cursor. The dot is `dim` by default, `good` after a successful
Separation, `accent` while a Job runs, and `bad` after a failure.

**Classes.** `sf-track`, `sf-track-hit`, `sf-track-main`, `sf-track-title`, `sf-track-meta`,
`sf-track-ic`, `sf-track-remove`, `sf-dot`, `is-selected`, `is-ok`, `is-run`, `is-bad`; `sf-recent`,
`sf-recent-row`, `sf-recent-hit`, `sf-recent-title`, `sf-recent-meta`, `is-missing`, `is-off`,
`is-disabled`.

**Do.** Keep the play and remove controls outside the hit target so a row click selects rather than
plays. Use the dot with adjacent status text.

**Don't.** Do not make the whole row a button, do not use amber for a resting dot, and do not add a
second line of metadata.

### Output rows

**Anatomy.** `sf-output-row` is a 40 px-minimum flex row with a one-pixel top `line` separator; the
first row has no separator. The main column wraps a 12.5 px name, a badge cluster, and, when needed,
a repair line. The duration is 10.5 px mono dim. The play and export controls are compact round icon
buttons on the shared `sf-control--icon` box: 32 px square, with no Quasar inline sizing.

**States.** A playing row carries `is-playing`: a `panel2` background with an 8 px radius. The
version tab is the authority for which Artifact set is displayed, so there is no separate row
selection state. `is-unavailable` moves the name to `bad-dim` and
shows `sf-output-repair`, which names the repair in `warn` and offers the matching action. A
not-yet-separated Track shows `sf-placeholder`, a dashed `line2` row.

**Classes.** `sf-output-row`, `sf-output-main`, `sf-output-name`, `sf-output-badges`,
`sf-output-repair`, `sf-output-duration`, `is-playing`, `is-unavailable`, `sf-placeholder`.

**Do.** Show the two primary outputs and the Original first; reveal the secondary Stems behind Show
all. Give every unavailable row a repair that says what will fix it.

**Don't.** Do not add a second row-highlight state: the version tab already says which version is on
screen, and `is-playing` is the only state the stylesheet paints. Do not use a spinner or a generic
failure icon for unavailable; the named repair is the state.

### Transport and A/B

**Anatomy.** `sf-transport` is a `panel` card with a `line` border, the 12 px radius, 12 px by 14 px
padding, and a 14 px flex gap. The 42 px round play button is the one large control.
`sf-transport-main` holds a baseline line and the Waveform. `sf-now-title` is 12.5 px at weight
600 and ellipses; the time is 10.5 px mono dim. `sf-waveform` is a 36 px positioned strip that draws
the peak envelope on two stacked canvases: the base is `line2`, the played overlay is `accent`
clipped to the position, and the 2 px playhead is `accent`. The server hands the strip its
normalised amplitudes as data and the page paints each bitmap once when the transport arrives and
again when the strip settles to a new size, never on a frame loop. The placeholder is a dashed `line2`
baseline.
A transparent range input fills the strip so click, drag, arrow keys,
Home/End, and focus stay native. The strip also carries the Section: a
`sf-waveform-section` shade between two `sf-waveform-handle` boundary controls
that sit above the native range so pointer, focus, and keyboard reach them. A
Section row (`sf-section-row`) sits below the strip inside `sf-transport-main`:
the `sf-section-title`, the In and Out `sf-section-input` fields, the
`sf-section-length` readout, and compact Clear and Export Section actions.
`sf-transport-right` holds the A/B group, the Mixer toggle, and the compact
Export button. `sf-ab` is a `well`
field with a `line` border, 8 px radius, and 2 px padding; its label is 9.5 px
uppercase dim. `sf-ab .q-btn.is-active` adds `accent-soft`, `accent`, and an
inset `accent-line` ring. `sf-mixer-toggle` is a compact `sf-control` beside A/B;
when the Mixer source is on it carries `is-active` with the same `accent-soft`
fill and inset `accent-line` ring.

**States.** Play toggles between play and pause. The strip is disabled when there is no preview or
the host is degraded. A missing envelope sets `is-placeholder`, draws a dashed `line2` baseline, and
keeps the strip seekable; a manifest-listed sidecar that is missing invalidates its set (ADR 0004),
while a set that never listed one draws the placeholder. While the Mixer is the source the strip
carries `is-mix` and dims the dry row's envelope, because the temporary mix has no envelope of its
own. The played tint and playhead follow the audio element between server updates; the elapsed label
and slider value still update once per second. Under `prefers-reduced-motion: reduce` the
played-edge and playhead transitions are suppressed; both still update from the media clock, so
progress stays readable. A/B has one active side: Original or the newest Render
at 100% Speed. When the active version is not that set, neither side is lit rather than mislabelling
it. A visible fineprint reason explains a disabled B when a Render exists but none is at 100% Speed.
The Mixer toggle is active only while the Mixer source is on, and absent when the active version
carries no Stems. One hidden `<audio>` element, `.sf-player`, serves the whole page with
`preload=none`; changing versions resets its source and position.

The Section row appears on the Original and on every Render set. With no Section the fields are
empty, the length is an em dash, Clear is disabled, and the handles are dim ghosts at 0 and the
duration (`is-ghost`); the strip carries `is-unset` and draws no shade. Dragging a handle or
committing a field creates the Section and defaults the opposite edge to 0 for an out-first
Section and to the duration for an in-first Section. The strip shades between the handles with
`accent-soft` and `accent-line`; a set handle is `accent`. Handles are `role=slider` with
`aria-valuemin`, `aria-valuemax`, `aria-valuenow`, and an `aria-valuetext` in `m:ss.mmm`; fields
carry the Section In/Out labels. A drag snaps to 10 ms, a typed value accepts 1 ms, arrows move
10 ms, Shift-arrow moves 100 ms, and the minimum length is 100 ms. An In or Out field is
default, hover (`line-hover` border), and focused (`accent-line` border with an accent
outline). While a field is mid-edit the row carries `is-editing` and
`data-section-ready=false`, so work started from the row cannot read an uncommitted
boundary; Clear stays enabled. With a Section set, Play starts at In, or resumes from a paused
position inside it, and stops once at Out on the media clock; it never repeats. A position at
Out or outside the Section restarts at In. A changed Out updates the armed stop, and Clear, a
Track or version switch, A/B, or pause disarms it. Export Section is a compact `sf-control`
after Clear. It is enabled only with a committed Section, a selected dry output, and no
running Job; it opens the Export sheet in Section mode and never starts a Job by itself.
Switching an Output version, Track, or A/B clears the Section, while switching the playing
output within the version keeps it.

**Classes.** `sf-transport`, `sf-play-lg`, `sf-transport-main`, `sf-transport-line`, `sf-now-title`,
`sf-transport-time`, `sf-waveform`, `sf-waveform-canvas`, `sf-waveform-played`,
`sf-waveform-playhead`, `sf-waveform-hit`, `sf-waveform-svg`, `sf-waveform-section`,
`sf-waveform-handle`, `is-ghost`, `is-dragging`, `is-mix`, `is-placeholder`, `is-unset`,
`sf-section-row`, `sf-section-title`, `sf-section-field`, `sf-section-label`, `sf-section-input`,
`sf-section-length`, `sf-section-value`, `sf-section-clear`, `sf-section-export`, `is-editing`,
`sf-transport-right`, `sf-ab`, `sf-ab-label`, `is-active`, `sf-player`.

**Do.** Keep one player and one transport for the page. Route every play action through the same
preview state, including the Mixer source. Keep the seek control native underneath the drawing so
keyboard and screen-reader behaviour survive. Keep the two Section handles above that range so both
the seek and the boundaries stay reachable. Keep Export Section an explicit row action beside Clear;
the transport and row Export buttons keep writing whole outputs.

**Don't.** Do not add native audio controls, a second `<audio>`, a second seek slider, or per-row
Waveforms. Do not make the Section handles a second seek control, and do not move the shaded
Section as a block. Do not call the Section a trim, selection, region, clip, range, or marker. Do
not draw a spectrum, spectrogram, or visualizer, add zoom or editing, or carry a playback position
across a version change. Do not keep the Mixer on across A/B. Do not offer Save original in Section
mode.

### Mixer

![The Mixer on the +3 · 90% Render: the Mixer toggle is active, now-playing reads Mixer · +3 · 90%, Vocals is soloed in amber at +3.0 dB, the Waveform strip is dimmed for the Mixer source, and the other Stems sit at their own gains.](docs/screenshots/mixer.png)

*The Mixer on the +3 · 90% Render. One card carries the per-Stem gain, Mute, and Solo; the same
transport plays the temporary lossless preview.*

**Anatomy.** `sf-mixer` is a full-width `sf-card` directly below `sf-transport` and above
`sf-two-up`. `sf-mixer-head` is a card head with the `sf-card-title` "Mixer", a `sf-mixer-badge`
cluster, the compact **Export mixdown** action (`sf-mixer-export`), and a compact
`sf-mixer-reset`; the badge cluster carries "Updating" and "Clipping". Each
`sf-mixer-row` is a 40 px-minimum flex row with a one-pixel top `line` separator: `sf-mixer-stem` is
the 12.5 px Stem name, `sf-mixer-ms` holds two 32 px `sf-control--icon` toggles labelled M and S,
`sf-mixer-gain` is the gain slider, and `sf-mixer-db` is a 10.5 px mono readout in a 46 px column.
The slider has a 5 px track, a 12 px thumb, and the `accent` selection. The card lists the Stems in
presentation order, without the Instrumental.

**States.** The Mixer has a source state: off (the card is editable, the toggle is flat, the
transport plays the current row) and on (`is-active` on the toggle, the transport plays the mix, and
now-playing reads `Mixer · <version>`). The card is absent when the active Output version carries no
Stems; a version with Stems but an unavailable master shows the existing `sf-output-repair` and
disables the toggle. Mute and Solo are mutually exclusive per Stem: `is-muted` uses `muted`,
`is-soloed` uses `accent`, and each toggle exposes `aria-pressed`. A render in flight sets
`is-updating` on the card and keeps the old source; a failed render keeps the old source and shows
the coded error with a Retry. A mix whose post-gain peak exceeds full scale sets `is-clipping` on the
badge. The card never carries a playing-row highlight. Export mixdown is visible with the card and
enabled even with an empty audible set — the sheet refuses that case, not the button. It is disabled
when the version's master is missing, a Separation is active or queued for the Track, no media
engine is configured, or a save dialog is in flight. With Preview playback degraded the card still
renders and its gain, Mute, and Solo controls stay editable; the transport's source toggle is absent,
no preview render starts, and Export mixdown stays enabled because the Job needs no player.

**Classes.** `sf-mixer`, `sf-mixer-head`, `sf-mixer-badge`, `sf-mixer-export`, `sf-mixer-reset`,
`sf-mixer-row`, `sf-mixer-stem`, `sf-mixer-ms`, `sf-mixer-gain`, `sf-mixer-db`, `sf-mixer-toggle`,
`is-active`, `is-updating`, `is-clipping`, `is-muted`, `is-soloed`, `is-unavailable`.

**Do.** Keep one player and one source; the Mixer is another source for the same transport. Show the
card only for a Stem-bearing Output version. Keep the controls editable while the source is off, and
keep Export mixdown on the card head as the card's only Export action. Name the version in
now-playing. Keep the −24…+12 dB range and the 0.5 dB step across every row.

**Don't.** Do not add a second `<audio>`, a second transport, or per-row native controls. Do not add
per-Stem meters; the one clipping badge is the level evidence. Do not persist the Mixer state or
write it into an Artifact or an Artifact manifest. A Mixdown is the one Export whose bytes reflect
it. Do not use "volume", "fader", or "mix" in copy.

### Keyboard shortcuts

**Anatomy.** The transport, Outputs, and Mixer share one map:

| Action | Keys |
| --- | --- |
| Play / Pause | Space |
| Seek back / forward | Left / Right (5 s) |
| Fine seek back / forward | Shift+Left / Shift+Right (1 s) |
| Original / B side | A / B |
| Play an Output | 1–9 |
| Mute / Solo the Selected Stem | M / S |
| Keyboard shortcuts | ? |

`sf-kbd` is a 20 px inline key cap: 1 px `line` border, 4 px radius, `well`
background, 10.5 px `mono` at `text`, 5 px inline padding, and an 18 px minimum
width. `sf-shortcuts` is the Keyboard shortcuts dialog card in the shared dialog
host from ADR 0019, `min(520px, 92vw)` wide. Its rows are `sf-shortcut-row`: the
`sf-shortcut-action` label on the left and the `sf-shortcut-keys` caps on the
right, 7 px apart, grouped under `sf-card-title` headings Transport, Outputs,
Mixer, and Help. The rail footer carries a compact `sf-control--icon` with the
`keyboard` icon and the Keyboard shortcuts tooltip beside Settings and About.
Each control with a shortcut grows a `{action} ({keys})` tooltip and
`aria-keyshortcuts`; only a key name that is a word is translated, so `Space` is
localised and `A`, `1`, `←`, and `?` are not.

The Mixer row for the Selected Stem carries `is-selected`: a 2 px `accent` bar
pinned to the row's left edge with an inset box shadow, leaving the row
background and the `is-muted`/`is-soloed` text colours untouched. The row carries
a 10 px leading inset so the bar does not touch the Stem name. It is a
selection, not a playing-row highlight and not keyboard focus.

**States.** Space is Play/Pause even when a button has focus; Enter activates the
focused control. A text field owns every printable key, and the seek range,
Section fields and handles, and Mixer gain sliders own the arrows, so the map is
inert there. Any open dialog owns the window, except that `?` toggles the
Keyboard shortcuts dialog and Escape closes it. 1–9 play the Output at that
position in the active Output version; a repeated digit is a no-op, an
unavailable Output is a no-op, and a stems Render set has no master row, so
position 1 is its first Stem. A and B keep A/B's existing behaviour: the Mixer
source turns off and the Section clears. Seek is clamped to the duration, not the
Section; held arrows repeat at most ten steps a second. M and S act on the
Selected Stem from anywhere, edit the stored Mixer state even when the Mixer
source is off, and survive the detail refresh that follows a toggle or a
transport action. The Selected Stem defaults to the first Stem and follows a
Mixer row click or focus and any Output play that resolves to a Stem; it is
session-only and per Track. Settings → Behaviour → Keyboard shortcuts turns the
whole map off; off removes the key hints and `aria-keyshortcuts`, keeps the
footer icon and the dialog, and the dialog says the shortcuts are off.

**Classes.** `sf-kbd`, `sf-shortcuts`, `sf-shortcut-row`, `sf-shortcut-action`,
`sf-shortcut-keys`, `is-selected`.

**Do.** Keep one table for the listener, the hints, the ARIA, and the dialog.
Keep Space as the transport key outside the owning fields, sliders, handles, and
dialogs. Keep the seek range and Section controls native. Keep every action
available from its visible control. Keep the off switch.

**Don't.** Do not bind Loop until ADR 0026 is reopened. Do not intercept a key a
focused field, slider, handle, or dialog owns. Do not add a second player, a
client-side transport copy, or a global OS hook. Do not make a repeated digit
toggle, and do not let a digit switch Output versions. Do not use "hotkey",
"keybinding", "focused Stem", or a permanent cheatsheet. Do not let an
unavailable action scroll the page.

### Job bar and progress

**Anatomy.** `sf-jobbar` is the one bottom bar for a running Job: `flex: none`, 44 px minimum
height, `rail` background, a top `line` border, 6 px by 16 px padding, and a 12 px gap. It carries a
running `sf-dot`, an 11.5 px job line (ellipsised at 42%), an optional 10.5 px detail (34%), a
flexible linear progress, a 10.5 px mono percentage in a 38 px column, and a compact Cancel. The
rail's cache meter is `sf-bar`: a 4 px `line` track with an `accent` fill.

**States.** The bar is present only while a Job is active; otherwise the same bottom slot is empty
or shows the Export status bar. The progress value is the Job's own progress, never a simulated
value. A stalled Separation adds `sf-stall` inside its card rather than replacing the bar.

The page also keeps one clipped `sf-sr-only` status region, `role=status` with
`aria-live=polite` and `aria-atomic=true`, built before any Job starts. It announces the Job start
and each stage change once; percentage ticks and details stay silent. A batch's item-counter
changes are progress inside one stage and stay silent; entering that stage announces its first
item once. Completion, failure, and cancellation stay on the alert toast, or on the card's alert
notice when that is the only surface, so nothing speaks twice.

**Classes.** `sf-jobbar`, `sf-job-text`, `sf-job-detail`, `sf-job-progress`, `sf-job-pct`,
`sf-dot is-run`, `sf-bar`, `sf-sr-only`; `sf-waveform` belongs to the transport, not the Job bar.

**Do.** Keep one Job bar for the one active Job. Use `sf-bar` for a passive meter and `sf-waveform`
for the seek control.

**Don't.** Do not stack a second progress bar, add a spinner, or move the Job bar into a card.

### Drop zone and empty state

**Anatomy.** `sf-empty` centres its child in the main pane. `sf-empty-card` is `min(560px, 100%)`
wide with a 14 px gap: a 24 px title, a 13 px `muted` lede, the drop zone, an optional YouTube row,
and an optional model note. `sf-dropzone` is a `well` field with a dashed `line2` border, the 12 px
radius, 30 px by 20 px padding, centred content, and a 6 px gap. Inside are a `muted` upload icon, a
13 px weight-600 title, and 11.5 px `muted` subtext.

**States.** The drop zone is default, hover (`panel2` with an `accent-line` border), focused (the
shared 2 px `accent` outline), and disabled (`is-disabled`: 0.55 opacity, default cursor, no click,
removed from the tab order). It is a `role=button` activated with Enter; Space stays the Play/Pause
shortcut. The empty state is the only place in the shell that uses 24 px type, and its title is the
page's `h1`.

**Classes.** `sf-empty`, `sf-empty-card`, `sf-empty-title`, `sf-lede`, `sf-dropzone`,
`sf-drop-icon`, `sf-drop-title`, `sf-drop-sub`, `is-disabled`, `sf-model-card`, `sf-or`.

**Do.** Keep the empty state to one action and one alternative import path. Use `sf-or` as the
divider with its one-pixel rules.

**Don't.** Do not add illustration, a hero image, or a second primary action in the empty state.

### Notices, warnings, and errors

**Anatomy.** `sf-notice` is the inline failure card: `bad-line` border, `bad-bg` surface, 10 px
radius, 12 px by 14 px padding, 5 px gap, and a 16 px bottom margin. Its headline is 12.5 px weight
600 `bad-text`; the action is 11.5 px `bad-action`; the Details disclosure holds the 10.5 px mono
`bad-dim` code, job, and log path. `sf-stall` is the warning card: `warn-line` border, `warn-bg`
surface, 10 px radius, 10 px by 12 px padding; its text is 11.5 px `warn`. `sf-banner` is the
full-width top banner with a `warn-bg` surface, a bottom `warn-line` border, 10 px by 14 px padding,
and 12 px `warn` text; `sf-banner-degraded` is the degraded-mode variant with a volume-off icon, a
12 px weight-600 headline, and a 10.5 px hint. `sf-field-error` is inline validation text in
`bad-text`.

**States.** A failure is persistent until a later attempt replaces it; a toast may announce it, but
the inline notice is the durable record. The Details disclosure is collapsed by default and holds
the raw code and log actions. Degraded mode is announced at the top of the main pane, never silently
hidden.

**Classes.** `sf-notice`, `sf-notice-headline`, `sf-notice-action`, `sf-notice-detail`,
`sf-details`, `sf-details-actions`; `sf-stall`, `sf-stall-text`; `sf-banner`, `sf-banner-degraded`,
`sf-banner-text`, `sf-banner-headline`, `sf-banner-hint`; `sf-field-error`, `sf-unavailable`.

**Do.** Say what failed and what to do next in the headline and action. Put the raw detail behind
Details. Use `warn` for caution and `bad` for failure.

**Don't.** Do not signal failure with colour alone, do not show a raw trace or an unlabelled icon,
and do not use a modal for a failure that belongs inline.

### Toasts and dialogs

**Anatomy.** Toasts are Quasar notifications with the shell's semantic colours, an eight-second
lifetime, and a close button. Dialogs are a `ui.dialog` with a `ui.card().classes("sf-card ...")`:
`sf-export-modal` is `min(480px, 94vw)`, `sf-youtube-modal` and `sf-restore-modal` are
`min(560px, 94vw)`, `sf-settings`
names the Settings card, `sf-about` names the About card, `sf-diagnostics` is `min(720px, 94vw)`, and a remove confirmation
is the plain `sf-card` with an `sf-title` and `sf-lede`. A document dialog reuses
`sf-about about-document` and shows the text in `pre.sf-licence-text`: mono 11 px, `bg`, a `line`
border, an 8 px radius, and a 58vh maximum height. The model gate is inline, not a modal: `sf-gate`
is a `well` field with a `line2` border, 10 px radius, 6 px gap, and 12 px padding; its title is 13
px weight 600, its summary 11.5 px, its metadata 10.5 px mono, and its notice 11 px `warn`.

**Restore offer.** `sf-restore-modal` reuses the dialog card, `sf-title`, `sf-lede`, and
compact footer actions. Under the title and close control sits an `sf-restore-list` column
that scrolls inside its own box (`max-height: min(55vh, 440px)`, 2 px row gap) so the
footer stays visible and the page never scrolls. It holds one `sf-restore-row` per Track:
a dense checkbox, the origin icon (`music_note` for a local file, `movie` for YouTube),
and the Track title. Rows are newest first and every checkbox starts checked. An optional
`sf-fineprint` line reports pruned entries. The footer is a quiet flat **Clear list**, a
flat **Not now**, and the primary **Restore selected**; the close control, Escape, and the
backdrop all behave as Not now. The card is `min(560px, 94vw)` and has no second surface,
elevation, or new token.

**States.** Every toast is an alert (`role="alert"`), eight seconds, and dismissible. A Job outcome
that reports only in its card, such as a failed Separation or Render, uses that card's alert notice
instead, so the outcome is announced once either way. Under `prefers-reduced-motion: reduce` the
dialog, menu, tooltip, and toast transitions are suppressed; dialogs still open, focus still moves,
and the focus ring and ripple remain. A long document scrolls inside its own `pre`, not in the
page. The consent dialog is a
one-time gate; declining disables the YouTube surfaces for the session rather than showing the
dialog again. The Restore offer opens only when the Workspace is empty, the record has at
least one valid entry, and the run has not dismissed it; a page reload does not re-ask.
Every row starts checked, and unchecking excludes it from the restore. **Restore selected**
is disabled while no row is checked, so confirming an empty selection changes nothing.
Dismissing keeps the record; **Clear list** clears only the record, closes to the normal
empty state, and toasts. A failed entry after confirmation adds a warning toast with the
count; a full restore closes without a toast. A record with no valid entries shows neither
the modal nor a note and is pruned. The single-mode Export sheet's Imported file block reuses
the summary column and places one flat action at its start; it is secondary to the format choice
and the Export button. Below the format list and above the summary, every single, Section, and
Batch mode carries one `sf-export-normalize` checkbox: **Normalize peak to −1 dBFS** for a
single Export or a single Section, **Normalize set peak to −1 dBFS** for a Batch or Section
Batch, with the `sf-fineprint` hint "Brings the loudest sample to −1 dBFS. MP3 can decode
slightly above it." The choice is off by default, remembered per Track for the session alongside
the format, survives a format or scope re-render, and is disabled while the sheet is busy or a
save dialog is open.
Section mode replaces that block with the Section facts (In, Out, Length) and, when the version
has batch targets, a `sf-export-scope` group of two `sf-control` choices: This output and All
outputs in this version. The chosen scope carries `is-active` and `aria-pressed`; switching to
the batch scope shows the existing folder picker and per-item results bar. Batch mode lists every
resulting filename in card order under a Files row, with the chosen format's suffix; changing the
format, scope, Section, or Output version re-renders the list, and submission freezes the
template that produced it. A single Section
export's save dialog starts from the suffixed name but stays editable.

Mixdown mode is the sheet's third mode. It shows the Output version, one balance row per mixed
Stem (the Stem name, its Mixer gain, and Muted, Soloed, or Muted by Solo), the Section facts (In,
Out, Length) when the snapshot carries one, the three formats, the peak-normalize choice, the
destination, and the default name. The balance is a tight column with a 2 px row gap; each 22 px-minimum row flexes the Stem
name, puts the gain in a fixed 46 px mono readout, and right-aligns the state label, and `is-muted`
sets the Stem name and gain readout to `muted`. With Peak normalize off, a positive last measured
Preview peak adds the Clipping warning as an `sf-stall`; with it on, a neutral fineprint note
replaces the warning because the written copy is brought to −1 dBFS. Neither blocks the Export.
When no channel is audible the sheet shows "Nothing is audible" and
disables Confirm. Mixdown mode has no scope group, no Save original block, and no batch: it writes
one file. The sheet freezes the balance when it opens, so editing the Mixer underneath cannot
change what it will submit.

**Classes.** `sf-export-modal`, `sf-export-body`, `sf-export-footer`, `sf-export-confirm`,
`sf-imported-action`, `sf-export-scope`, `sf-export-section-facts`, `sf-export-normalize`,
`sf-export-batch-names`, `sf-export-batch-name`; `sf-mixdown-balance`,
`sf-mixdown-row`, `is-muted`, `sf-mixdown-stem`, `sf-mixdown-db`, `sf-mixdown-state`; `sf-settings`,
`sf-about`, `sf-about-mark`, `sf-licence-text`; `sf-youtube-modal`, `sf-gate`,
`sf-gate-title`, `sf-gate-summary`, `sf-gate-meta`, `sf-gate-notice`; `sf-restore-modal`,
`sf-restore-list`, `sf-restore-row`, `sf-restore-icon`, `sf-restore-title`.

**Do.** Use a dialog for a flow that needs confirmation: Export, YouTube consent, remove, licence
documents, diagnostics. Keep the toast for transient acknowledgement.

**Don't.** Do not use a modal for an inline failure, do not put page scrolling inside a dialog,
and do not stack a third dialog layer: confirmation, consent, and licence documents may open over
one dialog, and nothing may open over those.

### Settings, format, and YouTube rows

**Anatomy.** `sf-setting-row` is a flex row with space-between, a 16 px gap, and 8 px vertical
padding. `sf-setting-main` is a 2 px-gap column: a 12.5 px weight-550 label and a 10 px `dim` value
or hint. There is no divider; the spacing carries the grouping. Settings orders Storage, Separation
models, Behaviour, Export, and Support; About holds the app mark, the version rows, and the licence
rows. Behaviour opens with the Language row: a setting row whose action is a dense select offering
System, English, and Română in their own names. Storage places the Restore list row after Clear
recent files: the label is **Restore list**, the value is the recorded count with the "from last
time" hint or **Nothing to restore**, and the action is a flat **Clear list** that is disabled when
the count is zero. It reads the recorded count only and never scans manifests. Separation models
lists every pinned model in pin order: one `sf-setting-row` per model with the user-facing label
(Standard, Fine-tuned, Six stems) over a `sf-fineprint` line carrying the Stem count, the decimal-MB
size, and **Installed** or **Not installed**. A `sf-fineprint` total under the section title reads
**Model weights: {installed} installed · {all} for all models**; the first figure sums the installed
pins and the second every pin, and zero installed reads 0 MB. An absent model's row carries one flat
**Download** action; an installed model's row carries one flat **Remove weights** action. The
section has no selector or preferred-model marker; the Separation card remains the only place that
chooses the model. Download opens the full model-licence notice in a `ui.dialog` over Settings,
reusing the gate's title, summary, identity, files, notice, and consent line with **Download model**
and **Cancel**; the notice omits the gate's **Licence details** button because the notice is already
complete. One accepted notice covers every pinned model. Remove weights opens a plain confirmation
over Settings: an `sf-title` naming the model, an `sf-lede` naming the decimal size and stating that
existing Stems are kept, and the destructive **Remove weights** and flat **Cancel** actions.
Confirming deletes that model's weight files, partial downloads, and install marker synchronously;
the row returns to **Download**, the installed total drops, and a positive toast reports the freed
size. Both dialog layers are the confirmation and consent layers the dialog rule allows. Model
sizes use decimal MB and are never added to the Cache's binary MB/GB figures. Export holds the
Export filename template: one setting row with the label and hint on the left and the text field
plus a flat **Reset to default** on the right. Below the row, a `sf-fineprint` block lists the six
tokens, the optional `[...]` group rule, and the doubled brace and bracket escapes; an inline
`sf-field-error` reports invalid syntax without replacing the last valid template. The preview sits
under an `sf-versions-label` subheading and is a block of five `sf-fact` rows (Original, Stem,
shifted and slowed Stem, Mixdown, Section) rendering base names through the same tool, followed by
a `sf-fineprint` that the Format row supplies the extension and long Track titles are shortened.
`sf-format-row` is a `well` field with a `line2` border, 9 px radius, 7 px by 10 px padding, and a 10 px gap: a 12 px radio, a
`sf-format-main` column with a 12.5 px name and a 10.5 px `muted` size estimate. `sf-yt` is a 7
px-gap column; `sf-yt-row` is a stretch flex row with an 8 px gap, a dense outlined input, and a
primary import button. The field error is 11.5 px `bad-text`, the status 11.5 px `good`, and the
disclaimer 11 px `dim` at line-height 1.45.

**States.** A format row is default, hover (`line-hover` border), and active (`accent-line` border,
`accent-soft` fill, filled `accent` radio with an `accent-deep` inset). A YouTube field is default,
busy (input and button disabled), declined (disabled with a status line), and error (inline
`sf-yt-error` plus Details). The Restore list row is present with a recorded count and a flat
enabled Clear, or empty with **Nothing to restore** and the Clear disabled; clearing it toasts
and leaves cached audio and Recent files untouched. A model row is absent (Download), installing
(the same model-download progress sentence as the Separation card plus **Cancel**), or installed
(flat **Remove weights**). The installing state also mirrors an install started from the Separation
card or the service, matched by the Job's model title. A failure adds an inline `sf-notice` under
the row and leaves its action in place: a failed download keeps **Download** and adds the coded
headline and action, Details, and **Retry download**; a failed removal keeps **Remove weights**
while the model stays installed and adds Details but no Retry. If the failure deleted some weight
files before it stopped, the row turns **Not installed**, offers **Download**, and keeps the
notice, so the next download is the recovery path. Starting that
download clears the notice; an unrelated model's download leaves it visible. Download, Remove
weights, Retry, and Clear cached audio are disabled while any Job is queued or running; Cancel stays
enabled for that row's install. An offline failure shows the
existing no-connection copy. A disk-full failure also shows **Clear cached audio**. The timer updates
the status line, action, and total in place from the Job snapshots and re-enables the actions when
the Job ends; it never re-hashes weights or rebuilds the dialog, so an open Details disclosure stays
open. An Export template field is default,
valid (typing persists and re-renders the preview), or invalid (inline `sf-field-error`; the stored
value and preview keep the last valid template). Reset restores and persists the shipped template.
The preview follows the selected Track's title, or the fixed example when no Track is open.

**Classes.** `sf-setting-row`, `sf-setting-main`, `sf-setting-label`; `sf-format-list`,
`sf-format-row`, `sf-format-radio`, `sf-format-main`, `sf-format-name`, `sf-format-size`,
`is-active`; `sf-yt`, `sf-yt-row`, `sf-yt-input`, `sf-yt-button`, `sf-yt-error`, `sf-yt-status`,
`sf-yt-disclaimer`.

**Do.** Use a setting row for a label and its value or action. Use a format row for a mutually
exclusive choice with a size estimate.

**Don't.** Do not introduce a new row shape for one control, and do not use a format row as a plain
button.

## 5. Layout Principles

The shell is a two-column grid: a fixed 292 px rail and a `minmax(0, 1fr)` main pane, at 100vw by
100vh. Below 1150 px the rail steps to 260 px. The shell has `overflow: hidden`; every scrollable
region owns its own scrollbar.

The rail stacks the brand, the Import actions, the Track list (flexible), the Recent list (up to
38vh), and the cache footer. Its paddings are 16 px by 16 px by 10 px for the brand, 4 px by 12 px
for the add block, 12 px by 8 px for the Tracks, 10 px by 8 px for Recent, and 10 px by 14 px by 12
px for the footer.

The main pane stacks an optional banner, `sf-scroll`, the Job bar, and the hidden player.
`sf-scroll` owns the main scroll: 24 px top, 28 px right, 28 px bottom, and 28 px left. Inside it,
`sf-detail` is capped at 980 px and uses an 18 px vertical rhythm: header, signal path, transport,
the `sf-two-up` Pitch and Separation pair, then Outputs. `sf-two-up` is two equal columns with an 18
px gap, collapsing to one column at the same 1150 px step.

Cards use the 12 px `--radius` and 16 px padding. The window is 1280 by 820 by default with a 1024
by 700 minimum, set in `integration/window.py`; the shell must stay usable at the floor, not only at
the default. The Job bar is at least 44 px tall; the Export status bar occupies the same slot when
no Job is running.

The gap scale in use is 1, 2, 4, 5, 6, 7, 8, 9, 10, 12, 14, 16, and 18 px. Read it as: 1–2 px for
hairline offsets, 4–6 px inside a control or a tight stack, 8–10 px between controls and inside a
row, 12–14 px for control padding and group gaps, 16 px for card padding and headers, and 18 px
between detail sections. Larger values belong to a named surface: 20 and 30 px for the drop zone, 24
and 28 px for the main scroll padding. Do not invent an intermediate step for one composition.

New content belongs in one of four places:

- A Track-level group goes in a card in the main pane, in the detail rhythm.
- A global control goes in the rail, below the brand and above the Track list.
- A Job-level surface goes in the Job bar slot at the bottom of the main pane.
- A flow that needs confirmation goes in a modal card.

## 6. Depth and Elevation

The shell is flat. Depth comes from a surface step and a one-pixel border, not from a drop shadow.
The named surfaces run `bg` → `rail` → `panel` → `panel2`, with `well` as the recessed field inside
a card. `panel2` is the selected or hovered step above `panel`; `well` is darker than `panel`
because it is a recess, not a height.

Use a border when a region needs an edge: `line` for cards and passive separators, `line2` for an
interactive control or a selected row, and `line-hover` for the hover outline of a field. Step the
surface when the region is a card (`panel`), a hovered or selected row (`panel2`), or a field inside
a card (`well`). Use the rail surface for chrome and bottom bars, not for content cards.

There is no drop shadow on the shell's own surfaces or on a dialog. The only shadows there are
rings: the inset `accent-line` on the active A/B side, the `accent-deep` inset in the selected format
radio, and Quasar's focus ring. Quasar's `q-card` shadow is reset on dialog cards, so a dialog is
flat like every other surface. Do not add elevation to a card, a dialog, or a bar. The near-black
palette has little room for a shadow to read, and a shadow on a dense row makes the row look
detached from its list.

## 7. Do's and Don'ts

### Do

- Do use `theme.py` tokens and the `sf-` patterns before adding a class.
- Do keep compact controls at the shared 32 px and 36 px geometry.
- Do use amber for one primary-sized action per surface.
- Do announce a degraded capability in the UI, at the top of the main pane.
- Do use `sf-control` for the compact box instead of Quasar's `size=sm`.
- Do use mono for time, percentages, semitones, paths, and codes.
- Do keep the 12 px card radius and reuse the smaller 6, 8, 9, and 10 px radii already attached to a
  pattern.
- Do give an unavailable Artifact a named repair.
- Do add or update a UI test under `tests/ui/` for a visible change.

### Don't

- Don't show Quasar blue, gradients, glass, or decorative shadows.
- Don't add a colour literal outside `theme.py`.
- Don't use colour alone to signal state; pair it with a label or an action.
- Don't introduce a new font size or radius without a pattern that already uses it; a genuinely new
  size goes into the token block first.
- Don't use inline styles where a token or class exists.
- Don't add `size=sm` to a control that is already `sf-control`.
- Don't add a second `<audio>` element or per-row native controls.
- Don't add per-Stem meters or persist Mixer state.
- Don't let the page scroll; scroll the rail lists and the main pane.
- Don't use a modal for an inline failure.
- Don't add a marketing hero, a light theme, or a decorative illustration.

## 8. Responsive Behaviour

This is a desktop window, not a responsive website. The window opens at 1280 by 820 and has a 1024
by 700 floor; it is resizable between them and larger. The shell does not reflow for a phone, has no
mobile breakpoints, no hamburger menu, and no touch-specific layout.

There is one breakpoint: at 1149.98 px and below, the rail steps from 292 px to 260 px and
`sf-two-up` collapses from two columns to one. That keeps the main pane usable at the 1024 px floor.
Above the breakpoint, the detail remains capped at 980 px rather than stretching to the far edge.

Content scrolls inside its region. The rail's Track list and Recent list scroll independently; the
main pane scrolls in `sf-scroll`; the Job bar and the rail footer stay put; document dialogs scroll
inside their `pre`. The page itself never scrolls, and the shell never grows past 100vh.

Long values truncate rather than push a control out of reach: Track titles, metadata, the
now-playing title, and Job text each ellipsis. The Job bar caps its primary text at 42% and its
detail at 34%, so Cancel and the percentage stay visible. At the 1024 px floor, the rail leaves
roughly 764 px for the main pane; the two-up pair has already collapsed, and action rows wrap
through `sf-actions`. The Section row wraps through its own `flex-wrap`, so In, Out, length,
Clear, and Export Section stay reachable instead of clipping at the floor.

## 9. Agent Prompt Guide

Before adding or changing UI, work through this list:

1. Read `src/stemforge/ui/theme.py`, the relevant rules in `SHELL_CSS` in
   `src/stemforge/ui/page.py`, and this document.
2. Reuse a token and an existing `sf-` pattern. Name the pattern in the change; do not invent a
   parallel class for the same job.
3. If a genuinely new token is needed, add it to the token block (`theme.TOKENS_CSS`) first and
   update the token table here in the same change. The token-table test compares the two.
4. Keep the compact geometry. Use `sf-control`, `sf-control--icon`, and `sf-control--primary`; do
   not reach for Quasar's `size=sm`.
5. Add or update a UI test under `tests/ui/` that pins the visible behaviour or the marker, not the
   CSS string.
6. Run `scripts/check.sh`; the design-doc test must pass.
7. If the change is visual, capture a screenshot for the pull request description only; never commit
   it as an asset.
8. Walk the accessibility checklist at the end of this document for every control you touched.

## 10. Accessibility checklist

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
- [ ] **No asset.** A screenshot belongs in the pull-request description only; never commit one.

The page-wide pass and its evidence live in [the Accessibility verification record](docs/verification/accessibility.md).
