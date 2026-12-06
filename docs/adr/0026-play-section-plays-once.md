---
status: accepted
---

# Play Section plays once to the out point

Loop is deferred: the Section Loop prototype measured an exact-zero seam at every native WebKitGTK repeat boundary, and ADR 0023 rejects a second playback engine to hide it. Without a playback action, a Section would only change the Waveform shade and the exported bytes, so pressing Play would still play the whole Track and the Section would look inert. Play Section fills that gap without reviving Loop: it plays the current Preview source from In and stops once at Out.

Play Section is a one-shot action, not a repeat mode. It uses the one hidden `<audio>` and the same selected source, Mixer state, and presentation gain as normal Preview. It never seeks back to In: stopping at Out is the end of the action, so the seam that blocks Loop is never crossed. That distinction is what keeps ADR 0023's one-player rule and the Loop deferral intact.

**Decision.** The Section row carries Play Section beside Clear and Export Section. It is enabled only with a committed Section and a playable transport source, and a field mid-edit disables it. Clicking it seeks to In and starts playback. A client-side animation-frame guard reads the media clock and pauses at Out; the one-second `timeupdate` round trip is too coarse for a practice boundary. The guard is armed by a hidden data marker and reports its stop through a hidden button, so the server adopts Out as the paused position without a second event model. A changed Out updates the armed stop. Clear, a Track or version switch, A/B, pause, playback failure, or the end of the media disarms it. Normal Play remains whole-track.

**Considered options:** making the main Play button obey the Section (rejected — it would silently change the whole-track transport and still need the same out guard); using the existing one-second `timeupdate` event to pause (rejected — it can overshoot Out by most of a second); rendering a temporary Section file and playing it once (deferred — it would need the Section preview worker and transport remapping, and one-shot playback does not need a new file); a Web Audio graph or second audio element (rejected by ADR 0023); native `<audio loop>` (rejected by the measured gap, which is why Loop is deferred).

**Consequences:** Play Section stops within one animation frame of Out on the measured hosts; the stop precision follows the browser's media clock rather than the Export's sample-accurate boundary, and the export boundaries are unchanged; Loop stays deferred and can be revisited only when the recorded WebKitGTK/WebView2 re-test passes; a Section play that ends at the Track end reports Out rather than zero; the Section row gains one compact action and one hidden client marker and signal, while the one player, one transport, and one Preview source stay intact.
