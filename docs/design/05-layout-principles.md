# 5. Layout Principles

[Design index](../../DESIGN.md)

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
