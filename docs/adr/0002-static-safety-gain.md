---
status: accepted
---

# Gain is normalized only on request; a shared static gain protects full scale

Pitch renders use `--ignore-clipping` so the relative level of the stems is preserved, but Rubber Band can overshoot full scale, and summing stems into the Instrumental can do the same. Rather than normalize each artifact (which would break the mix) or run a limiter (which would colour transients), each artifact set (import, separation, pitch render) records one static gain only when its loudest sample exceeds 0 dBFS, bringing the peak to −1 dBFS. The gain is stored in the manifest and applied when previews and exports are encoded; master float32 WAVs keep their headroom and are never rewritten.

**Consequences:** A/B may have a level difference when the gain engages unless the player volume-matches; loudness normalization, dynamic limiting, and per-stem normalization are deliberately absent from v0.1.0.

## Amendment — Peak normalization

The automatic pipeline still never normalizes. Presentation gain remains one set-scoped attenuation, recorded only when the set's loudest sample exceeds 0 dBFS, and it is still applied to Previews and Exports. An Export may additionally **peak normalize** the copy it writes. Peak normalize is an explicit per-Export choice; it uses the same −1 dBFS sample-peak target and is scoped to the Export's selection: one file for a single Export or a Mixdown, and one gain for the whole Artifact set in a batch. It is computed after the Section cut and the set's Presentation gain, applied once in the encoder, and never written into an Artifact. ADR [0025](0025-export-may-derive-a-copy-at-export-time.md) owns the export-time derivation.

**Consequences:** a hot file that Presentation gain already brought to −1 dBFS is unchanged by peak normalize; a quiet file or a quiet Section can be lifted to −1 dBFS; a batch keeps its internal balance; a silent selection is written unchanged with no measured peak. Loudness normalization, true-peak limiting, and normalization of cached Artifacts remain absent.
