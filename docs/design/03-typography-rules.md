# 3. Typography Rules

[Design index](../../DESIGN.md)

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
