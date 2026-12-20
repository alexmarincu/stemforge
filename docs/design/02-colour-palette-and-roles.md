# 2. Colour Palette and Roles

[Design index](../../DESIGN.md)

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
