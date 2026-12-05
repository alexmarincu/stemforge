---
status: accepted
---

# Export may derive a copy at export time

A Section export writes only the audio between a Section's in and out points; a Mixdown writes a sum that no Artifact holds; peak normalization writes a scaled copy. All three share one shape: the bytes do not exist until the Export runs, and caching them would turn a transient user choice into cached audio. The issue's central fork was whether each derivation becomes a new Artifact or a copy produced only for the Export.

**Decision.** An Export may encode a copy derived at export time from one Artifact or from an Artifact set. A derived copy is never cached, never listed in a manifest, never counted as cached audio, and never overwrites an existing file. It is encoded in the chosen Export format with the same gain policy as a full Export; a Section export applies the Section's start and end samples before encoding and ignores the Mixer. A batch Section export applies the same Section to every batch target. The source Artifact and its Artifact set are unchanged.

A derived copy is not an Artifact and does not form an Artifact set. There is no manifest, no cache entry, no eviction, and no way to select it as an input. The written file is the only thing that survives the Job.

**Considered options:** caching the derivation as an Artifact (rejected — a transient Section, Mixdown, or normalization would become a cache entry with a manifest, eviction, invalidation, and the false promise that it can be used as a source); copying the source bytes and rewriting the container (rejected — it cannot change format, apply gain, or guarantee sample-accurate boundaries); streaming a virtual byte range (deferred — it removes the render cost but adds a byte-to-sample endpoint and more failure modes; the temp-file route is the v1 shape); treating a Section export as a separate operation (rejected — it would duplicate the format, destination, collision, free-space, progress, cancel, and history behaviour of Export).

**Consequences:** the Export Jobs accept an optional Section, whose start and end samples are part of the Job identity; a Section export validates its duration more tightly than the general 50 ms tolerance, with WAV and FLAC exact and MP3 keeping its encoder-frame tolerance; a Section export filename carries a Section suffix, applied to every item in a batch; Mixdown and peak normalization must use this policy and do not create cache entries; no cache or manifest schema changes; the Original master is eligible for a single Section export, while a batch Section export uses the existing batch targets and never adds the master. The Section preview that Loop plays is a Preview, not an Export derivation, and ADR 0023 governs it.
