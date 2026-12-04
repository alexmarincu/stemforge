---
status: accepted
---

# A Render is one pitch and Speed pair

A Render captures exactly one `(semitones, speed)` pair: Pitch is an integer in −12…+12, Speed an integer percentage in 50…150, and `(0, 100%)` is the Original rather than a Render. One pair produces one Render set and one Output version. The Render key covers the source, the scope, the pair, the sorted input hashes, and the engine identity. Speed never alters pitch or formants; Pitch never alters Speed or duration.

The alternative was a pitch × Speed matrix: independent selectors over cached artifacts, or a tab per pitch with Speed applied at Preview. That would make the Cache, the eviction unit, Outputs versioning, batch Export planning, and A/B each answer “which Speed” separately, while the user auditions one pair at a time; it would also invite a version count no tab strip can present. A Render is the unit the user asks for and judges, so it is the unit that is stored and versioned.

Speed is stored as an integer percentage because percent is the unit the interface steps by, the presets use, and the labels show; a decimal ratio would put equality and rounding into the value that defines cache identity. One Rubber Band pass applies both dimensions (`--time` of `100 / speed`, with `-p` passed in the same invocation). Two sequential passes cost about 1.65× the single pass and produce a different result, not an equivalent one, so the single pass is chosen for cost and for its one-pass artefacts rather than as an optimisation that preserves output.

The render manifest schema becomes version 2 and gains `speed_percent` and `duration_s`. A version-1 render manifest reads as 100% Speed, and every existing version-1 Source and Separation remains readable. An older bundle sees a version-2 manifest as newer and ignores the set rather than presenting a slowed Render as unshifted. At 100% Speed the Render key omits Speed, so every existing 100% key stays byte-for-byte valid and re-rendering an existing pair remains a Cache hit.

A/B compares only at equal Speed. The Original is always 100% and 0 semitones; the B side names the newest Render at 100%, not the newest Render overall, so creating a slowed set never removes A/B for the sets that still match the Original. Slowed sets are never A/B-able. This leaves ADR 0002's set gain measured on the final outputs, ADR 0004's manifest-as-truth model, and ADR 0021's one Separation per Source unchanged.

**Considered options:** a pitch × Speed matrix (rejected — a second dimension ripples through Cache layout, eviction, Outputs, batch Export, and A/B, and no user auditions both dimensions independently); two sequential Rubber Band passes (rejected — slower and a different result, not an equivalent one); a decimal or rational Speed (rejected — percent is the interface unit and exact in JSON); extending schema version 1 with an optional field (rejected — an older bundle would present a slowed Render as 100%); A/B following the active tab (rejected — it changes the “B names a stable set” contract and makes the reference move as the user browses).

**Consequences:** every pair is a full Render set, so the Cache grows with the number of pairs a user tries; slowed sets cannot be A/B-ed against the Original and say why; every view, Export target, filename, duration and space check carries Speed; the 100% key must never gain a field; version-1 manifests stay readable but are never rewritten; the 50% lower bound is settled by listening before release, and widening the range later is free while narrowing it would orphan cached sets.
