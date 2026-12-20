# 4. Solution Strategy

Six decisions explain most of the code.

1. **Canonical audio at import.** Every Source is decoded once into stereo 44.1 kHz
   float32 WAV, and every stage reads that copy (ADR
   [0001](../adr/0001-canonical-audio-format.md)).
2. **A serial Job queue with one worker thread.** `JobRunner` owns a FIFO queue, runs at
   most one Job, and publishes immutable `JobSnapshot` values that the UI polls every
   400 ms (ADR [0003](../adr/0003-serial-jobs-one-worker.md)). Separation alone gets a
   Python worker process for crash isolation.
3. **Artifacts are manifests plus files, not database rows.** Each committed directory
   carries a schema-versioned manifest written last; `ArtifactStore` discovers state by
   scanning manifests and never infers it from a filename (ADR
   [0004](../adr/0004-artifact-manifests-not-database.md)).
4. **Staging plus one atomic promotion.** A Job writes only inside `staging/<job_id>/`,
   writes the manifest last, then promotes the whole directory with one rename. A
   failure, cancel, or crash leaves committed Artifacts untouched (ADR
   [0012](../adr/0012-recovery-discards-unfinished-work-never-finished-work.md)).
5. **An adapter at every external tool.** `MediaTool`, `PitchEngine`, `SeparationEngine`,
   and `YouTubeTool` are protocols with one production implementation each; pipeline
   functions depend on the protocol, so tests inject fakes.
6. **One application facade for the UI.** `WorkspaceService` is the only application
   object the UI may call; per-feature collaborators stay internal, and the import
   contracts enforce it (ADR
   [0013](../adr/0013-one-application-facade-per-feature-collaborators.md)).

[Architecture index](../../ARCHITECTURE.md)
