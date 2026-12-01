---
status: accepted
---

# One Source keeps one Separation, tagged with its model

StemForge offers three Separation models — Standard, Fine-tuned, and Six stems — with different quality, speed, and Stem sets. A Source can still hold only one Separation. The committed set records the Separation model and its revision, and choosing a different model replaces the set only after an explicit confirmation. Render sets built on the replaced Separation become stale; they are marked, never deleted.

**Considered options:** keeping one Separation per `(Source, model)`, like Render sets (rejected — the cache layout, eviction unit, Outputs versioning, and batch Export planning would all grow a second dimension, and Pitch Render would have to answer "which Separation does this set belong to" for every request); keeping a bounded history of replaced Separations (rejected — the Cache is a rebuildable store, not a project library, and nothing else in it keeps superseded versions); replacing silently (rejected — a user who compares models would lose the set they were listening to without being told).

**Consequences:** comparing two models costs a re-Separation, and the previous set is gone once the new one commits; the confirmation names both models and the Render sets that will go stale; the Outputs card, batch Export, Preview, and Pitch Render keep reading one current Separation, so none of them needs a model selector of its own; the manifest's model and revision fields become the only provenance of which weights produced a set, so they must be written even when the model is the default. Reopening the comparison question later is a fresh decision with a cache migration, not a configuration change.
