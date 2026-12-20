# 8. Responsive Behaviour

[Design index](../../DESIGN.md)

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
