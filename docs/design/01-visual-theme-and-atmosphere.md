# 1. Visual Theme and Atmosphere

[Design index](../../DESIGN.md)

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

![The StemForge Workspace after a Separation at v0.4.0: the left rail lists the demo Track and the main pane shows the transport with its Waveform strip and Section row, the Mixer card with four Stem rows, the Pitch & Speed card at 100%, and Outputs listing the Original, Vocals, and Instrumental.](../screenshots/workspace.png)

*The Workspace after a Separation. The rail-and-detail shell keeps the Track list, the transport,
and the Outputs card in one window; the Mixer card sits between the transport and the Pitch & Speed
card, which sits at 100%. The Waveform strip fills the width under the play control with the
Section row beneath it.*

![The Pitch & Speed card set to plus three semitones and 90% Speed, the +3 · 90% version selected with the rendered Vocals and Instrumental listed, and the transport's Waveform strip above.](../screenshots/pitch.png)

*A +3 semitone / 90% Speed Render, with the +3 · 90% version tab active; the Waveform strip and
Outputs follow that version. A/B is unlit because no Render set is at 100% Speed. The amber accent
appears on the active tab, the primary action, and the progress fill, nowhere else.*
