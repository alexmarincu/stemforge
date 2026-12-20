# 10. Quality Requirements

These are the scenarios the architecture is meant to satisfy, and the mechanism that
does the work.

| Scenario | Mechanism |
|---|---|
| The window opens on a machine without torch or the model | NiceGUI, torch, and Demucs are imported late; `--self-test` proves the runtime without downloading weights. |
| A 30-minute Separation reports progress and can be cancelled | Eight-minute blocks, monotonic JSONL progress, a cancel token, and the worker's stdin watch plus process-tree termination. |
| Preview is unavailable but Separation, Export, and Mixdown still work | Preflight marks Preview degraded (exit 4), the page announces it, and no other Job path depends on GStreamer. The Mixer card stays editable, its Mixdown action stays enabled, and the Mixdown Job needs no player. The Restore offer still opens cached Tracks; only playback is unavailable. |
| The app works offline after the model is installed | The worker sets `HF_HUB_OFFLINE=1` and reads the verified local weights; local import, Render, Separation, and Export make no network calls. |
| A restart offers the last open Tracks and reopens them from the cache | The Restore record is projected from the Workspace, validated metadata-only after the startup sweep and cap, and reopened from committed manifests with no Job, origin read, network call, or Recent write; a missing Render falls back to Original. |
| Cache eviction never closes or corrupts the open Workspace | Live keys protect a Source and its Renders; eviction is whole-set and runs before staging, never over a file a Job holds. |
| A restart discards only unfinished work | Staging, tmp, partial, and replacement residue are swept; committed manifests, settings, model weights, and recent entries remain. |
| An import lands completely or not at all | The manifest is written last inside staging and the directory is promoted with one rename. |
| A failed Export leaves no file at the destination | Encode in staging, copy to a destination `.partial`, verify, `fsync`, then rename; every handled failure removes the partial. |

[Architecture index](../../ARCHITECTURE.md)
