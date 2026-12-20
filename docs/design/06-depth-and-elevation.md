# 6. Depth and Elevation

[Design index](../../DESIGN.md)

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
