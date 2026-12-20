# 1. Introduction and Goals

StemForge takes a local audio file or one public YouTube video, decodes it once into a
canonical WAV, and runs it through Demucs, Rubber Band, and FFmpeg without sending audio
anywhere. The window stays interactive while a Job runs, every Job is cancellable, and a
restart never destroys finished work.

Four quality goals explain most of the code:

| Goal | What it forces |
|---|---|
| Local-first and offline | No account, telemetry, or upload. The only network operations are the explicit model download and a YouTube import the user requests. |
| A responsive window during long Jobs | One background runner thread, immutable Job snapshots polled by the UI, and Separation in a separate worker process. |
| Reproducible per-platform packaging | Frozen onedir Bundles, pinned vendor binaries, pinned Python wheels, and a generated licence tree. |
| No data loss on cancel or crash | Staging directories plus one atomic promotion per Artifact set; recovery sweeps residue but never deletes committed work. |

[Architecture index](../../ARCHITECTURE.md)
