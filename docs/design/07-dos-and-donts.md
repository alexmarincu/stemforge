# 7. Do's and Don'ts

[Design index](../../DESIGN.md)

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
