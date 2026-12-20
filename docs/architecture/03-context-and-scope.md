# 3. Context and Scope

## 3.1 System context

StemForge is a single-user desktop program, with no StemForge server, account service, or
cloud storage.

```mermaid
flowchart LR
    user["User"]
    app["StemForge desktop app"]
    files["Local audio files"]
    cache["Local cache, models, settings, logs"]
    youtube["YouTube"]
    hf["Hugging Face model host"]
    dialogs["Native open and save dialogs"]
    libs["Host GTK, WebKitGTK, GStreamer, WebView2"]

    user -->|imports, separates, renders, exports| app
    user -->|copies exports to| files
    app -->|reads and writes| cache
    app -->|reads one chosen file| files
    app -->|downloads one video on request| youtube
    app -->|downloads pinned weights once| hf
    app -->|opens and saves through| dialogs
    app -->|draws the window with| libs
```

Everything inside the solid app box is StemForge: the NiceGUI page, the application
facade, the Job runner, the pipeline functions, the engine adapters, the artifact store,
and the separation worker. The host libraries, the bundled vendor binaries, the model
weights, and the user's filesystem are external.

## 3.2 External interfaces

| Interface | Direction | Role | Failure handling |
|---|---|---|---|
| FFmpeg and ffprobe | Out | Probe, decode canonical WAV, encode MP3 previews, exports, the temporary Mixer mix, and the Mixdown's staging mix, measure peaks. | Coded `media.*` errors; a missing vendor binary is `preflight.bundle_damaged` (exit 8). |
| Rubber Band | Out | Render one Pitch and Speed pair for the Track or each Stem in one pass, with formants preserved. | `pitch.engine_missing` or `pitch.render_failed`; the Job leaves no partial output. |
| Deno and yt-dlp | Out | Extract and download one YouTube audio stream in-process. | Classified `import.youtube_*`, `import.network`, and extractor-drift errors. |
| Pinned Separation models | In | `htdemucs`, `htdemucs_ft`, and `htdemucs_6s`, each downloaded per model from Hugging Face after one consent. | `separation.model_missing` or `separation.model_download_failed`; every weight file's SHA-256 is verified again before every Separation. |
| GTK 3, WebKitGTK 4.1, Soup 3 | In | Native window on Linux. | Missing window stack is fatal for native mode (exit 3), but `run.sh` retries in browser mode. |
| GStreamer | In | In-app Preview on Linux. | A missing element is a degraded mode (exit 4), announced in the UI. |
| WebView2 and .NET 4.8 | In | Native window on Windows. | Fatal (exit 5); the portable ZIP carries the offline bootstrapper. |
| Native open/save dialogs | In | Choose local audio and the Export destination. | A cancelled dialog is not an error; untrusted or malformed paths are coded selections. |
| Local filesystem | In and out | User source files and Export destinations. | Coded `import.file_unavailable`, `export.write_failed`, `storage.*`. |

## 3.3 What is outside the boundary

- The operating system's window stack, audio stack, and C++ runtime are host-provided;
  YouTube and Hugging Face are network services StemForge calls but does not control.
- The model weights are third-party data with no granted licence and are not part of the
  Bundle (ADR [0009](../adr/0009-demucs-weights-are-downloaded-not-bundled.md)).
- The user's original audio is never modified; Export writes a new file only.

[Architecture index](../../ARCHITECTURE.md)
