---
status: accepted
---

# Waveform envelopes are derived sidecars committed with their Artifact set

Every playable output in a committed Artifact set records a precomputed peak envelope as a JSON sidecar, `<output>_waveform.json`, listed in the set's manifest under the role `<output>_waveform`. The envelope holds 1,000 buckets of the mono peak `max(|L|, |R|)` read from the float32 master, as linear amplitude with four decimals, plus the master's duration and a sidecar schema version. It is derived presentation data, not an Artifact: it is never played, mixed, exported, or counted as cached audio.

The envelope is measured in the same FFmpeg pass that measures the set's Presentation gain, written into `staging/<job_id>/` before the manifest, and promoted by the same atomic directory rename (ADR 0012). A failure in that pass fails the Job, so every set committed after this decision carries a sidecar for each of its playable outputs. The measurement happens before the Presentation gain is applied; the gain is one static value for the set, so the drawn shape is unaffected.

The UI reads only the output it is about to draw, through the same application seam that resolves Previews, and renders the peaks into a canvas. A set committed before this decision has no sidecar and is still valid; there is no backfill. Because every manifest-listed file is required (ADR 0004), a missing or size-mismatched sidecar invalidates its set exactly like a missing Preview. A present but malformed sidecar only drops the Waveform to its placeholder, and the seek control still works.

**Considered options:** embedding the peaks in `manifest.json` (rejected: every render-manifest read would parse every set's peaks), one set-level `waveforms.json` (rejected: drawing one strip would parse every output), an unlisted companion file (rejected: outside the manifest's integrity model), a separate envelope pass (rejected: the gain pass already decodes every master), and lazy backfill (rejected: it would rewrite committed sets or add a second cache lifecycle).

**Consequences:** the sidecar is about 7 KB at 1,000 buckets; the cache's directory-size accounting includes it; eviction and removal delete it with its set; a damaged sidecar is repaired by re-importing or re-rendering the set; and the strip cannot compare levels across outputs because each envelope is normalised per output when drawn.
