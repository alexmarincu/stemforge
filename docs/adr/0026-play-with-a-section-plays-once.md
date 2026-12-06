---
status: accepted
---

# Play with a Section plays once to the out point

Loop is deferred: the Section Loop prototype measured an exact-zero seam at every native WebKitGTK repeat boundary, and ADR 0023 rejects a second playback engine to hide it. Without Section-aware playback, a Section would only change the Waveform shade and the exported bytes, so pressing Play would still start at zero and play the whole Track. Play with a Section fills that gap without reviving Loop: it starts at In and stops once at Out.

This is one-shot playback, not a repeat mode. It uses the one hidden `<audio>` and the same selected source, Mixer state, and presentation gain as normal Preview. It never seeks back to In: stopping at Out is the end of the action, so the seam that blocks Loop is never crossed. That distinction is what keeps ADR 0023's one-player rule and the Loop deferral intact.

**Decision.** The transport Play is Section-aware. With a committed Section, a Play from outside the Section starts at In; a Play from inside resumes at the paused position. Playback stops once at Out. After that stop the clock sits at Out, so the next Play starts at In again. With no Section, Play keeps its whole-track behaviour. Row play actions use the same rule because they share the transport. The Section row carries only In, Out, Length, Clear, and Export Section; there is no separate playback action.

A client-side animation-frame guard reads the media clock and pauses at Out; the one-second `timeupdate` round trip is too coarse for a practice boundary. The guard is armed by a hidden data marker and reports its stop through a hidden button, so the server adopts Out as the paused position without a second event model. A changed Out updates the armed stop. Clear, a Track or version switch, A/B, pause, playback failure, or the end of the media disarms it.

**Considered options:** a separate Play Section button (rejected — it splits the one transport concept and the user still reaches for Play); making Loop pretend to be gapless with a client-side boundary watcher and seek-back (rejected by the measured seam and ADR 0023); using `timeupdate` to pause (rejected — it can overshoot Out by most of a second); rendering a temporary Section file and playing it once (deferred — it would need the Section preview worker and transport remapping, and one-shot playback does not need a new file); a Web Audio graph or second audio element (rejected by ADR 0023); native `<audio loop>` (rejected by the measured gap, which is why Loop is deferred).

**Consequences:** a Section-aware Play stops within one animation frame of Out on the measured hosts; the stop precision follows the browser's media clock rather than the Export's sample-accurate boundary, and the export boundaries are unchanged; pause/resume inside the Section keeps the position, while an outside or Out position restarts at In; Loop stays deferred and can be revisited only when the recorded WebKitGTK/WebView2 re-test passes; a Section play that ends at the Track end reports Out rather than zero; the transport gains one hidden client marker and signal, while the one player, one transport, and one Preview source stay intact and the Section row stays compact.
