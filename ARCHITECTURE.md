# StemForge architecture

StemForge is a desktop application that separates a Track into the Stems its
Separation model declares and one Instrumental, renders one Pitch and Speed pair in a
single Rubber Band pass that keeps Pitch's duration and Speed's pitch and formants, and
exports the result through a native save dialog. It runs entirely on the user's machine: a
NiceGUI page in a pywebview window, one serial Job queue, and a crash-isolated Demucs
worker.

This document describes the system as it is. The [README](README.md) tells the product
story, [`GLOSSARY.md`](GLOSSARY.md) defines the vocabulary, and [`docs/adr/`](docs/adr/)
records why each decision was made. When this guide and an ADR disagree about intent, the
ADR wins; when either disagrees with the code, the code wins.

## Contents

1. [Introduction and Goals](#1-introduction-and-goals)
2. [Constraints](#2-constraints)
3. [Context and Scope](#3-context-and-scope)
4. [Solution Strategy](#4-solution-strategy)
5. [Building Block View](#5-building-block-view)
6. [Runtime View](#6-runtime-view)
7. [Deployment View](#7-deployment-view)
8. [Crosscutting Concepts](#8-crosscutting-concepts)
9. [Architecture Decisions](#9-architecture-decisions)
10. [Quality Requirements](#10-quality-requirements)
11. [Risks and Technical Debt](#11-risks-and-technical-debt)
12. [Glossary](#12-glossary)

## 1. Introduction and Goals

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

## 2. Constraints

These constraints shape the code; they are not preferences.

| Constraint | Consequence in the code |
|---|---|
| GPL-3.0-only with Corresponding Source | [`LICENSE`](LICENSE), generated [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md) and [`SOURCE_OFFER.md`](SOURCE_OFFER.md), and a `LICENSES/` tree in every Bundle. |
| Python 3.14 only | `requires-python = ">=3.14,<3.15"` in [`pyproject.toml`](pyproject.toml); the frozen CPython is the only interpreter shipped (ADR [0020](docs/adr/0020-the-runtime-is-cpython-3-14.md)). |
| CPU-only torch | Torch is a direct dependency from the `pytorch-cpu` index, and both build scripts refuse a non-`+cpu` wheel. |
| Linux and Windows only, x86-64 with AVX2 | Preflight rejects other systems (exit 7); PyInstaller specs and packaging scripts exist only for these targets. |
| Host GTK 3, WebKitGTK 4.1, Soup 3, and GStreamer on Linux | The Bundle does not carry them; `run.sh` falls back to browser mode when the native stack is absent (ADR [0011](docs/adr/0011-the-linux-appimage-is-a-thin-host-dependent-wrapper.md)). |
| WebView2 and .NET Framework 4.8 on Windows | The Edge Chromium backend is asserted rather than allowing pywebview's legacy fallback; a missing runtime stops launch (exit 5). |
| No telemetry | The logger writes local files only; the diagnostics report is copy-only and never uploaded. |
| One public, non-age-gated YouTube video per import | The URL parser accepts one video id; playlists, channels, search pages, and cookies are rejected (ADR [0007](docs/adr/0007-youtube-import-is-pinned-and-cookie-free.md)). |
| Local Tracks capped at 30 minutes, YouTube at 15 | Import refuses longer audio after probing; Separation is planned in bounded blocks (ADR [0008](docs/adr/0008-separation-blocks-and-30-minute-cap.md)). |
| 8 GB RAM and 20 GB free disk recommended | Separation blocks hold peak memory near 2.7 GiB; preflight warns below 8 GiB RAM and 20 GiB disk, and flags 2 GiB disk as the hard floor. The default cache cap is 8 GiB. |

## 3. Context and Scope

### 3.1 System context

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

### 3.2 External interfaces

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

### 3.3 What is outside the boundary

- The operating system's window stack, audio stack, and C++ runtime are host-provided;
  YouTube and Hugging Face are network services StemForge calls but does not control.
- The model weights are third-party data with no granted licence and are not part of the
  Bundle (ADR [0009](docs/adr/0009-demucs-weights-are-downloaded-not-bundled.md)).
- The user's original audio is never modified; Export writes a new file only.

## 4. Solution Strategy

Six decisions explain most of the code.

1. **Canonical audio at import.** Every Source is decoded once into stereo 44.1 kHz
   float32 WAV, and every stage reads that copy (ADR
   [0001](docs/adr/0001-canonical-audio-format.md)).
2. **A serial Job queue with one worker thread.** `JobRunner` owns a FIFO queue, runs at
   most one Job, and publishes immutable `JobSnapshot` values that the UI polls every
   400 ms (ADR [0003](docs/adr/0003-serial-jobs-one-worker.md)). Separation alone gets a
   Python worker process for crash isolation.
3. **Artifacts are manifests plus files, not database rows.** Each committed directory
   carries a schema-versioned manifest written last; `ArtifactStore` discovers state by
   scanning manifests and never infers it from a filename (ADR
   [0004](docs/adr/0004-artifact-manifests-not-database.md)).
4. **Staging plus one atomic promotion.** A Job writes only inside `staging/<job_id>/`,
   writes the manifest last, then promotes the whole directory with one rename. A
   failure, cancel, or crash leaves committed Artifacts untouched (ADR
   [0012](docs/adr/0012-recovery-discards-unfinished-work-never-finished-work.md)).
5. **An adapter at every external tool.** `MediaTool`, `PitchEngine`, `SeparationEngine`,
   and `YouTubeTool` are protocols with one production implementation each; pipeline
   functions depend on the protocol, so tests inject fakes.
6. **One application facade for the UI.** `WorkspaceService` is the only application
   object the UI may call; per-feature collaborators stay internal, and the import
   contracts enforce it (ADR
   [0013](docs/adr/0013-one-application-facade-per-feature-collaborators.md)).

## 5. Building Block View

### 5.1 Layering and the import contracts

[`pyproject.toml`](pyproject.toml) declares one `layers` contract and three named
`forbidden` contracts. The layer order, from highest to lowest, is:

```text
ui
application | integration
pipeline
jobs | engines | artifacts | models | settings
domain | workers
worker_protocol
platform | errors | i18n
```

A layer may import lower layers, not higher ones. Siblings on one line are independent:
`application` does not import `integration`, `jobs` does not import `engines`,
`engines` does not import `jobs`, and `workers` does not import `domain`. The three
forbidden contracts add the named prohibitions:

- **UI never imports engines, workers, pipeline, jobs, or platform.** The UI may import
  `application`, `integration`, `domain`, `errors`, and `i18n`. Indirect imports are
  allowed so the facade can use the pipeline.
- **UI talks to the application facade only.** The UI may not import
  `application.service`, `application.state`, `application.views`,
  `application.renders`, `application.identity`, or
  `application.collaborators`.
- **Workers stay below the app.** A worker may not import `application`, `pipeline`,
  `engines`, `jobs`, `artifacts`, `domain`, `models`, `settings`, `integration`, or
  `ui`.

```mermaid
flowchart BT
    platform["platform"]
    errors["errors"]
    protocol["worker_protocol"]
    domain["domain"]
    workers["workers"]
    core["jobs | engines | artifacts | models | settings"]
    pipeline["pipeline"]
    app["application | integration"]
    ui["ui"]
    i18n["i18n"]

    protocol --> platform
    protocol --> errors
    domain --> protocol
    domain --> errors
    workers --> protocol
    core --> domain
    pipeline --> core
    app --> pipeline
    ui --> app
```

`platform`, `errors`, and `i18n` are independent base modules; none imports another.
`i18n` is stdlib-only, so every higher layer and `__main__` can resolve catalogue copy;
the platform layer keeps its no-StemForge-import rule, and the pre-window fatal path
passes translated chrome in from the caller rather than pulling it up from `platform`.
`workers` sits beside `domain` because both are foundation code: the separation worker needs
`worker_protocol`, `platform`, and `errors`, but must not reach the server's pipeline or
application layers. Keeping it beside `domain` rather than under it makes that prohibition
explicit. `worker_protocol` is below both because the parent engine adapter and the worker
parse or format the same JSONL lines and exit codes; it is stdlib-only, so neither side
needs the other to agree on the wire format.

### 5.2 Packages and modules by layer

Every top-level package and every root module that occupies a layer in the import
contract.

| Unit | Responsibility | Key modules | Allowed dependencies |
|---|---|---|---|
| `ui` (package) | The NiceGUI page, theme tokens, formatting helpers, the error-code-to-catalogue mapping, failure view, feature cards, the Restore offer modal, and the Export sheet with its Mixdown mode. The Outputs card renders the application's joined Track view; it owns no copy. | `page.py`, `theme.py`, `formatting.py`, `failure.py`, `toast.py`, `components/` | `application`, `integration`, `domain`, `errors`, `i18n` |
| `application` (package) | The UI's one facade, shared Workspace state, Job ledger, per-feature collaborators including the Restore projection and cache-only reopen, the session Section, temporary-mix Preview, the Export and Mixdown freeze/submit seam, the Export filename template edit/preview seam, and the Outputs card's joined read. | `service.py` (`WorkspaceService`), `state.py` (`WorkspaceState`, `JobLedger`), `views.py`, `outputs.py`, `collaborators/` (including `restore.py`, `section.py`, `mix.py`, `export.py`) | `pipeline`, `jobs`, `engines`, `artifacts`, `models`, `settings`, `domain`, `platform`, `errors` |
| `integration` (package) | The OS edge: native dialogs, the media route, window configuration, path opener, diagnostics, and the Linux native announcement bridge. | `dialogs.py`, `media.py`, `window.py`, `linux_speech.py`, `shell.py`, `diagnostics.py`, `assets.py` | `artifacts`, `models`, `settings`, `pipeline.export_names`, `platform`, `errors`, `i18n` |
| `pipeline` (package) | The Job bodies and pure helpers: import, YouTube import, Separation, Render, Export, Mixdown, Save original, model install, the shared mix-source resolver, and the shared Source reconstruction from committed manifests. | `import_job.py`, `youtube_job.py`, `separation_job.py`, `pitch_job.py`, `export_job.py`, `export_batch_job.py`, `mix_source.py`, `mixdown_job.py`, `save_original_job.py`, `export_names.py`, `model_job.py`, `gain.py`, `source_manifest.py` (`source_from_artifact`) | `jobs`, `engines`, `artifacts`, `models`, `settings`, `domain`, `worker_protocol`, `errors` |
| `jobs` (package) | Job values, the runner thread, immutable snapshots, cancellation. | `job.py`, `runner.py`, `models.py` | `domain`, `platform`, `errors` |
| `engines` (package) | Adapters for FFmpeg/ffprobe, Rubber Band, the Separation worker, and yt-dlp. | `media.py`, `pitch.py`, `separation.py`, `youtube.py` | `domain`, `worker_protocol`, `platform`, `errors` |
| `artifacts.py` (module) | The cache layout, manifest parsing, staging, promotion, lookup, and LRU eviction. | `ArtifactStore` | `platform`, `errors` |
| `models` (package) | The pinned model records, the catalog of per-model stores, and the durable weights store. | `spec.py`, `catalog.py`, `store.py`, `models.lock.json` | `domain`, `platform`, `errors` |
| `settings.py` (module) | The one persisted JSON document: recent files, the Restore record, cache cap, consents, export directory, Export filename template, Interface language, preferred Separation model. | `SettingsStore` | `models`, `domain`, `platform`, `errors`, `i18n` |
| `domain` (package) | Immutable domain values and pure aggregates: Source, Track, Workspace, roles, the Section boundary model, the Export filename template parser/renderer, cancellation. | `models.py`, `workspace.py`, `roles.py`, `section.py`, `export_template.py`, `cancellation.py` | `errors` |
| `workers` (package) | The executable worker entry point; the only place torch and Demucs are imported. | `__init__.py` (`dispatch`), `separation.py` | `worker_protocol`, `platform`, `errors` |
| `worker_protocol.py` (module) | The JSONL event names, parser, exit codes, and block arithmetic shared across the process boundary. | `parse_event`, `format_event` | Standard library only |
| `platform` (package) | Paths, environment setup, preflight, the instance lock, resource roots, vendor binaries, process helpers, storage constants. | `paths.py`, `environment.py`, `preflight.py`, `instance.py`, `resources.py`, `binaries.py`, `process.py`, `storage.py` | Standard library and `platformdirs` only; no `stemforge` imports. |
| `errors.py` (module) | The one exception type, the cancellation subclass, and the stable code taxonomy. | `StemForgeError`, `JobCancelled`, `ALL_CODES` | Standard library only |
| `i18n` (package) | Per-locale JSON catalogues, message lookup with English fallback, plural forms, and Interface-language resolution. | `__init__.py`, `catalogs/en.json`, `catalogs/ro.json` | Standard library only; no other `stemforge` import. |

`assets/` is package data (icons and images), not importable code. Other root modules sit
outside the layer contract:

| Module | Responsibility |
|---|---|
| `__main__.py` | CLI parsing, launch order, headless modes, worker dispatch, fatal boxes. |
| `smoke.py` | `--self-test`, `--smoke-test`, `--smoke-separation`, and `--smoke-pipeline`. |
| `logging_setup.py` | App log, per-Job logs, and Job-log retention. |

### 5.3 Key types and where they live

| Type | Location | Contract |
|---|---|---|
| `WorkspaceService` | `application/service.py` | The only API the UI may call. It wires the stores, runner, engines, settings, and collaborators, and keeps the cross-feature operations `remove_track`, `open_recent`, the Restore offer/restore/clear, and `remember_output_version`. |
| `JobRunner` | `jobs/runner.py` | Owns the FIFO queue, the single active Job, dedupe by `Job.identity`, cancellation, and immutable `JobSnapshot` publication. |
| `Job`, `JobContext` | `jobs/job.py` | A `Job` is a kind, a non-empty identity tuple, a title, and a callable. `JobContext` is the pipeline-facing seam: progress, cancel token, and a Job-scoped logger. |
| `ArtifactStore` | `artifacts.py` | The only writer of artifact files. It owns `sources/`, `renders/`, `staging/`, manifests, promotion, lookup, and LRU eviction. |
| `ModelCatalog` | `models/catalog.py` | Every pinned model in pin order, each with its spec, its own store, and a cheap status. The preferred model resolves against it; the card's selector offers every pinned model. |
| `Workspace` | `domain/workspace.py` | The ordered, session-scoped set of Tracks; one Track per Source; snapshots are immutable. It is pure: the service owns locking. |
| `Track`, `Source` | `domain/models.py` | Immutable identity and on-disk locations. `Track` is the session handle; `Source` is the imported audio record. |
| `Source` reconstruction | `pipeline/source_manifest.py` | `source_from_artifact` rebuilds a `Source` from one committed manifest, preserving the recorded origin, origin kind, metadata, gain, paths, downmix flag, and content hash. Local import, YouTube import, and Restore share it. |
| `RestoreEntry` | `settings.py` | One Track's place in the persisted Restore record: Source id, selected Output version key, and rail position. The record is capped at 50 and read leniently. |
| `RestoreService` | `application/collaborators/restore.py` | Projects the Workspace into the record, validates the metadata-only offer, reopens Tracks from committed manifests without a Job, and owns clear and Clear-cache pruning. |
| `RestoreOfferView`, `RestoreOutcome` | `application/views.py` | The offer (availability, newest-first candidates, pruned count) and the restore result (opened Tracks with their version keys, skipped count). |
| `SettingsStore` | `settings.py` | Reads and writes one JSON document atomically; recent files, the Restore record, cache cap, export directory, Export filename template, Interface language, preferred Separation model, model consent, and YouTube consent. |
| `AppPaths` | `platform/paths.py` | The six writable roots: `data`, `cache`, `logs`, `models`, `config`, `webview`; construction never touches disk. |
| `PreflightReport` | `platform/preflight.py` | The six startup checks, exit-code mapping, degraded/fatal state, and JSON/human rendering. |
| `worker_protocol` | `worker_protocol.py` | Event names, `parse_event`/`format_event`, exit codes, output-name validation, and `block_count`. |
| `Translator`, `Locale` | `i18n/__init__.py` | Catalogue lookup with English fallback and plural selection; each locale's autonym and plural-rule name. |
| `LabelRef` | `domain/display.py` | One display label as a catalogue key and the context its template needs; views never carry pre-rendered labels. |
| `TrackOutputView` | `application/views.py` | The Outputs card's one read: every Output version, the effective version, the fallback flag, and whether a Separation exists. `OutputVersion` carries the ordered rows; `OutputRowView` carries a stable key, role, label, servable preview, export key, and primary flag. |
| `ExportFilenameTemplate`, `ExportFilenameContext` | `domain/export_template.py` | The pure template parser and renderer plus the resolved token values one render inserts. Parsing rejects an empty template, an unknown token, and an unmatched brace or bracket before rendering; the module never touches the filesystem or sanitizes a name. |
| `Section` | `domain/section.py` | One ordered, non-negative integer in/out pair on the canonical 44.1 kHz timeline, with an exclusive end. Placement and clamping keep the 100 ms minimum; the session and Export boundaries reject a shorter raw value. |
| `SectionView` | `application/views.py` | The transport's read of the stored Section: sample boundaries plus canonical seconds and length, scoped to one Track and Output version. |
| `SectionService` | `application/collaborators/section.py` | Holds the one session-only Section for an exact Track and Output version; a read for another pair forgets it. It is never persisted, manifested, or cached. |
| `MixerState`, `MixPreviewTarget` | `application/views.py` | One Track's session-only per-Stem Mixer state and the temporary Preview target the page polls. The state never persists; the target names a derived file, not an Artifact. |
| `MixSource` | `pipeline/mix_source.py` | One Output version's resolved Stem masters, its Presentation gain, its duration, and the input-set fingerprint; `resolve_mix_source` returns `None` rather than a partial set, and `None` is also the Mixdown's unavailability. The Preview service and the Mixdown Job share it. |
| `MixdownSnapshot`, `MixdownChannel` | `pipeline/mixdown_job.py` | The frozen inputs one Mixdown Job renders: Track and Source, Output version, title, Pitch and Speed, the fingerprint, duration, each mixed role's gain/mute/solo, and the optional Section. A later Mixer edit or version switch cannot move a queued Job. |
| `CodedText` | `domain/progress.py` | English text plus a stable stage/detail code and template context. It stays a `str` for logs and the headless CLI; `.text` is the plain form and `.code`/`.context` drive rendering. |

The application facade is also the composition root: it constructs `WorkspaceState`,
`JobLedger`, `ArtifactStore`, `ModelCatalog`, and the twelve collaborators, including the
Restore service, Section state, and Mixer preview services. A collaborator receives explicit
dependencies and never holds the facade.

### 5.4 Where changes belong

| Change | Files | Contract to preserve |
|---|---|---|
| Add a Job kind | `domain/models.py` (`JobKind`), a new or extended `pipeline/` function, the owning `application/collaborators/` module, a stage/detail code in `domain/progress.py` plus English copy, and `ui/page.py` if it needs a new failure surface. | A Job must return a mapping of string result keys or `None`; its `identity` must be stable while active; it must honour `ctx.cancel` at every checkpoint before the manifest write. |
| Add an engine adapter | A protocol and implementation under `engines/`, a field in `application.ServiceEngines`, wiring in `__main__._run_ui`, and a fake in tests. | The adapter must not import `jobs` or `pipeline`; take `CancelToken` from `domain.cancellation`; raise `StemForgeError` with an existing code; leave partials cleaned up. |
| Add an export format | `engines/media.py` (`ExportFormat`, codec/format maps, suffix), `pipeline/export_names.py`, `integration/dialogs.py` filters, and the Export card copy. | Export applies the set's recorded gain once, writes through a destination `.partial`, verifies tags before promotion, and never overwrites the source or an existing file. |
| Add or reorder an Output | `domain/roles.py` (`presentation_roles`, `non_vocal_roles`), `application/outputs.py`, `application/views.py`, and the card's copy. | The card and batch Export read the committed or rendered artifact's own Stem roles through `presentation_roles`; the page renders the joined view and never re-derives preview or export keys. |
| Add a UI card | `ui/components/<name>.py`, composition in `ui/page.py`, matching copy keys in `i18n/catalogs/en.json` and `ro.json`, formatting in `ui/formatting.py`, and calls on `WorkspaceService`. | The UI may import only `application`, `integration`, `domain`, `errors`, and `i18n`; it must render from snapshots and never mutate a store directly. |
| Change the cache policy | `platform/storage.py` (`DEFAULT_CACHE_CAP_BYTES`), `artifacts.py` (`plan_evictions`, `enforce_cap`, `sweep_stale`), `settings.py` (`cache_cap_bytes`), and Settings copy. | Eviction is whole-set, oldest-first, and never touches a live Source or its renders. Only Remove, LRU under the cap, and Clear cache delete cached audio. |
| Change the Restore offer or record | `settings.py` (`RestoreEntry`, `RESTORE_MAX_ENTRIES`), `application/collaborators/restore.py`, `application/service.py`, `application/views.py`, `ui/page.py`, `ui/components/settings.py`, and the catalogues. | The record is an additive projection of the Workspace, capped at 50. Validation is metadata-only after the startup sweep and cache cap. Restore opens from committed manifests with no Job, origin read, network call, or Recent write; Remove keeps its deletion and Clear cache prunes the record. |
| Add a platform check | `platform/preflight.py` (`CHECK_*`, `CheckResult`, `run_preflight`, `_exit_code_for`), `platform/binaries.py` or `resources.py` if it tests a file, `run.sh` fallback if it is non-fatal, and packaging notes. | Resource warnings never block launch; a fatal check maps to a stable exit code and a fatal message; a degraded capability is announced. |

## 6. Runtime View

### 6.1 Normal launch

`__main__.main` parses arguments, dispatches an internal worker before any app setup,
then resolves `AppPaths` and creates the roots. The single-instance lock is taken before
the preflight report, so a second launch never sweeps or touches artifacts.

```mermaid
sequenceDiagram
    autonumber
    participant OS as Launcher
    participant Main as __main__
    participant Env as platform.environment
    participant Lock as InstanceLock
    participant PF as preflight
    participant App as WorkspaceService
    participant UI as NiceGUI window

    OS->>Main: stemforge
    Main->>Main: scan for --worker, parse argv
    Main->>Env: configure()
    Env->>Env: create roots and set path environment
    Main->>Lock: acquire(config/instance.lock)
    alt lock held
        Main-->>OS: "already running", exit 0
    end
    Main->>PF: run_preflight(fail_on_degraded=false)
    PF-->>Main: report
    alt report.fatal
        Main-->>OS: fatal box, report.exit_code
    end
    Main->>App: construct service, sweep, enforce cap
    Main->>UI: configure page, window, media route
    Main->>UI: ui.run(native=true)
    UI->>App: on_startup -> runner.start()
    UI->>App: page build -> restore_offer
    App-->>UI: validated offer or unavailable
    Note over UI,App: poll snapshots every 400 ms
    UI->>App: on_shutdown -> runner.stop(), settings.save()
```

The heavy stack is imported late: `__main__` imports only argparse, logging,
multiprocessing, `platform.preflight`, and type-checking names; `_run_ui` imports NiceGUI,
the application facade, the engine adapters, integration modules, logging, settings, and
`ui.page`; `workers/separation.py` imports torch and Demucs inside `run()`. The frozen
contract adds `multiprocessing.freeze_support()` first in the main guard, so the
re-invoked worker does not re-run the app.

The page asks `WorkspaceService.restore_offer` while it builds, which is after
`sweep_stale()` and `enforce_cache_cap()` have returned. The offer reads committed
manifests metadata-only and starts no Job; the modal is the only user-visible result.

### 6.2 Headless modes

Every mode returns a process exit code and never opens the workspace window.

| Mode | What it does | Notes |
|---|---|---|
| `--preflight` | Runs the six checks and prints or writes the report. | `--json`, `--quiet`, and `--report PATH` apply. Exit codes: 0 ok, 3 window, 4 Preview degraded, 5 WebView2, 6 storage, 7 platform, 8 Bundle. |
| `--import PATH` | Runs one local import Job synchronously on a started runner, waits for idle, then prints a one-line result. | Uses the same `WorkspaceService` and pipeline as the UI; no NiceGUI import. |
| `--install-model [NAME]` | Runs the model install Job for a pinned model (default the preferred model in settings). | Requires `--accept-model-licence` when stdin is not a terminal; an accepted licence or an installed model skips the prompt. One consent record covers every pinned model at the shared notice version. |
| `--diagnostics` | Prints the copy-only diagnostics report. | `--report PATH` selects the diagnostics writer when no other mode is present. |
| `--self-test` | Checks the runtime, data roots, Bundle roots, assets, vendor binaries, and CPU torch build. | Emits a JSON report; `stemforge --self-test` is part of `scripts/check.sh`. |
| `--smoke-test` | Runs the self-test, then boots the local server headlessly and polls `/` for HTTP 200. | Used by the frozen-bundle CI gate. |
| `--smoke-separation [--model NAME]` | Runs a one-second synthetic WAV through the real worker with the named model's installed weights. | Never downloads; also asserts the worker's RSS ceiling. |
| `--smoke-pipeline` | Decodes a synthetic tone with FFmpeg, renders it +3 semitones at 90% Speed with Rubber Band, and exports it with FFmpeg. | Needs no weights and no network; both frozen-bundle smoke scripts run it. |
| `--worker separation` | Internal dispatch to `workers.separation.run`. | Scanned before argparse, environment setup, and the instance lock, so a second process can still run the bundled worker. |

The model-install Job precedes Separation: it verifies every installed file first (an
idempotent, offline success), otherwise requires current consent, resumes each file's
`.partial` with `Range`, hashes while writing, and promotes a file only on a size and
SHA-256 match. The marker is written once, after every file verifies. The page latches
one Separation request so a successful install can resubmit it once.

### 6.3 Import

A local import is one Job with four stage labels: Probing, Decoding, Reading metadata,
and Saving. The original file is read, never moved or modified.

```mermaid
sequenceDiagram
    autonumber
    participant UI as UI
    participant Svc as WorkspaceService
    participant Runner as JobRunner
    participant Job as import_job
    participant Media as FfmpegTool
    participant Store as ArtifactStore

    UI->>Svc: import_local(path)
    Svc->>Runner: submit(Job(import_local, identity))
    Runner->>Job: run(ctx)
    Job->>Job: hash file, probe, enforce 30-minute cap
    Job->>Store: find_source(source_id)
    alt already cached
        Job->>Store: touch_source(source_id)
    else new import
        Job->>Store: enforce_cap(estimate), stage(job_id)
        Job->>Store: copy native file into staging
        Job->>Media: decode_canonical -> canonical.wav
        Job->>Media: metadata, cover, peak
        Job->>Media: encode_preview(original.mp3, gain)
        Job->>Store: commit_source(manifest last)
        Store->>Store: atomic rename staging -> sources/<id>
    end
    Job->>Svc: finalize(source) -> Track
    Runner-->>UI: snapshot succeeded, result_keys
```

Details that matter to the rest of the system:

- The Source id is a BLAKE2b digest of the bytes, so a re-import reuses the cache and
  refreshes its LRU marker.
- The canonical WAV is `pcm_f32le`, 44 100 Hz, two channels. Mono is duplicated to
  dual-mono, multichannel is downmixed (`downmixed: true`), and the native file is kept so
  recovery can repair a missing canonical or preview.
- Preview is MP3 192 kbit/s with the presentation gain; the float32 master is never
  attenuated. `source.json` is written last and promoted with one rename, and the
  free-space estimate adds a 1.2 Job headroom plus a 1 GiB floor; the gate requires
  `max(1 GiB, estimate × 1.5)` on disk.

A YouTube import is the same Job shape with stage labels Checking video, Downloading
audio, Decoding audio, and Finishing. The URL parser accepts one video id; yt-dlp runs
in-process; two five-second politeness waits pace the request. A cached Source is reused,
and a surviving native file repairs the canonical and preview locally without the network.

### 6.4 Separation

The Separation card selects Standard, Fine-tuned, or Six stems and persists that
choice as the preferred model for the next Track. The gate describes the selected
model alone — its file count, size, Hugging Face repository, the shared licence
notice, and the one consent record — and its download installs that model. A
checksum failure leaves the other models verified.

A Separation's Stem set comes from its model: Standard and Fine-tuned produce the
standard four (Vocals, Drums, Bass, Other), and Six stems adds Guitar and Piano.
`domain/roles.py` keeps the standard four, the extended six, and their union.
Consumers do not hold a fixed five-output tuple: the committed `SeparationArtifact`
reads its roles from the manifest's `stems` (legacy manifests fall back to the
standard four), and a `RenderArtifact` reads its own recorded input roles. The
Outputs card and Batch export order the set with Vocals and Instrumental first,
Drums, Bass, then Guitar and Piano when present, and Other last. The Instrumental
is the float32 sum of that model's non-vocal Stems — three for Standard, five for
Six stems.

Separation crosses a process boundary. The parent pipeline verifies the selected model's
files, plans the blocks, spawns the worker, validates exactly the outputs the pin declares,
measures one gain, encodes previews, writes the manifest, and promotes the set. The
worker imports torch and Demucs, builds its bag from the verified local files, and writes
the model's Stems plus the Instrumental. The Job identity includes the model name and
revision, so switching models while a Separation is queued submits a new Job; the Job run
uses that model's store. The manifest records the model and revision, and the card reads
the committed set's model back from it after a restart. "Separate again" with a different
model confirms first, naming both models and the stems Render sets that become stale; the
old sets stay on disk and are marked stale through the existing manifest comparison (ADR
[0021](docs/adr/0021-one-source-keeps-one-separation-tagged-with-its-model.md)).

```mermaid
sequenceDiagram
    autonumber
    participant Job as separation_job (parent)
    participant Models as ModelStore
    participant Engine as WorkerSeparationEngine
    participant Worker as workers.separation
    participant Media as FfmpegTool
    participant Store as ArtifactStore

    Job->>Models: require_verified()
    Models->>Models: re-hash every weight file
    Models-->>Job: verified file set or separation.model_missing
    Job->>Media: probe(canonical.wav)
    Job->>Job: check free space and cache cap
    Job->>Job: block_plan(duration, block, crossfade, model, source hash)
    Job->>Store: stage(job_id)
    Job->>Engine: separate(canonical, staging, model_files, expected_stems)
    Engine->>Worker: spawn sys.executable --worker separation
    Worker->>Worker: load each verified safetensors, build BagOfModels
    Worker-->>Engine: hello (model, loaded Stem roles)
    Worker-->>Engine: stage model_load start/end
    loop each 8-minute block with 1-second crossfade
        Worker->>Worker: run every bag member over the segment, shifts=0
        Worker-->>Engine: progress (fraction, segment, eta)
    end
    Worker->>Worker: sum the non-vocal Stems -> instrumental.wav
    Worker->>Worker: rename every .partial.wav
    Worker-->>Engine: output x (Stems + Instrumental)
    Worker-->>Engine: done
    Engine-->>Job: the declared output paths
    Job->>Media: probe and validate each output
    Job->>Media: measure_waveform each master (gain + envelope)
    Job->>Job: presentation_gain(peaks)
    Job->>Media: encode one preview per output
    Job->>Store: commit_separation(manifest written last)
    Store->>Store: atomic rename staging -> sources/<id>/stems
```

The stdout protocol is JSONL, one object per line, each carrying `"v": 1`; stderr is
human log only. The event types are `hello`, `stage`, `progress`, `output`, `done`, and
`error`; unknown event names are ignored so a newer worker can add events without
breaking an older parent. Separate reader threads pump stdout and stderr so a large
Demucs log cannot block progress parsing.

The worker's argv carries the model name, revision, one `--model-path` and
`--model-stem` pair per verified file, device (`cpu`), canonical input, output directory,
threads, expected duration, and the block plan. A multi-file model becomes Demucs'
`BagOfModels` with one-hot weights in the loaded model's own `sources` order; Standard
and Six stems are one-member bags. Block mode uses `shifts=0` and Demucs' own
`overlap=0.25`; each bag member still sees its internal 7.8-second segments, and the only
new edge is the one-second linear crossfade at each boundary. Progress advances per bag
member and per segment.
Exit codes are part of the contract: `0` success, `2` handled failure with an `error`
event, `3` model unavailable, `4` invalid input. A hard timeout reports
`separation.engine_error` with `reason=timeout`.

Progress is monotonic: the worker owns 2%–88%, and validation, gain, and previews share
the rest. The UI shows the stage label and, for a YouTube import, the byte detail.

### 6.5 Render

A Render is an explicit action, not an automatic consequence of Separation. It captures
exactly one `(semitones, speed)` pair, reads either the original Track's canonical WAV or
every Stem the committed Separation produced, and never modifies its inputs.

- `scope=original` renders the canonical master into one output.
- `scope=stems` renders each committed Stem, then sums that set's non-vocal Stems in
  float32 to produce an Instrumental: three for a four-Stem Separation, five for Six
  stems.
- Semitones are integers in `-12..+12`; Speed is an integer percentage in `50..150`;
  `(0, 100)` is the Original and never a Render. One Rubber Band pass applies both:
  `rubberband -3 -F [-p <semitones>] [--time <100 / speed>] --ignore-clipping`, which
  selects R3, preserves formants, and keeps the relative level of the Stems. `-p` is
  omitted at 0 semitones and `--time` at 100% Speed. The engine validates the output
  duration against the input duration scaled by `100 / speed`, within the existing
  50 ms tolerance, before renaming its partial into place.
- A Render set's identity (`render_key`) hashes the source id, the scope, the pair, every
  input file hash, and the engine version/preset. Speed is hashed only when it is not
  100%, so every existing 100% key stays byte-for-byte valid and re-rendering a pair
  remains a Cache hit. A master Render can never answer a stems request, and a changed
  input produces a new set.
- The set records one presentation gain, its `speed_percent`, and its rendered
  `duration_s`, encodes one preview per output, writes its manifest last, and reuses an
  existing set without staging another. Render manifests are schema version 2; a
  version-1 Render reads as 100% Speed with no recorded duration and falls back to the
  Track duration.
- The space estimate is sized from the rendered duration (the input duration scaled by
  `100 / speed`), not the Track duration.

Each Render set is an independent Artifact. Rendering +3 does not modify the +1 set, and
a later Separation does not invalidate earlier Render sets; the UI marks a stems Render
based on an earlier Separation as stale rather than deleting it. One pair produces one
Render set and one Output version, never a pitch × Speed matrix. A/B compares only at
equal Speed: the Original is always 100% and 0 semitones, and the B side names the
newest Render at 100%.

### 6.6 Mixer preview

The Mixer is an explicit transport source, not a second player. It appears only for an
Output version that carries Stems, lists those Stems in presentation order without the
Instrumental, and sends every play action through the page's one `<audio>` and transport.
The source is off by default; turning it on names the active version in now-playing as
`Mixer · <version>`.

A settled Mixer change renders one temporary stereo file on the server instead of playing
N Stems in the browser (ADR 0023). The renderer reads the float32 Stem masters — never the
MP3 previews — applies each Stem's Mixer gain before the sum, then applies the Artifact
set's presentation gain once after the sum. It writes `tmp/mix-<digest>.flac` or, when the
post-gain peak exceeds full scale, float WAV, measures that peak for the Clipping badge
before encoding, and serves the result through the media route. A cancellable,
latest-wins worker debounces settled changes outside the Job queue and Job bar; the
previous file stays audible under Updating until its replacement is ready. Mute wins over
Solo, Solo narrows the audible set, and an all-muted mix renders silence.

The file is a derived Preview, not an Artifact: no manifest, no cache entry, no cache-cap
accounting, and no Export writes this file. A Mixdown is a separate Export that renders
its own staging mix inside the Export Job and never reads or replaces this one (see
[Mixdown](#mixdown)). It is deleted when the Mixer state, Output version, or Track
changes, when the source turns off, and by the startup sweep. A/B turns the source off;
the Original and Instrumental rows stay dry. A failed render keeps the previous source
and shows the coded error with Retry, and a version whose Stem master is missing shows the
existing repair action and disables the source toggle.

The card is rendered when Preview playback is degraded: its gain, Mute, and Solo controls
stay editable, the transport's source toggle is absent, and no preview render starts. The
Mixdown action remains available because the Export Job needs no player.

### 6.7 Export

Export copies one committed Artifact to a destination the user chooses. It never
writes over the source audio or an existing file; the only gains it can add are the
Artifact set's recorded Presentation gain and the optional Peak normalize choice. An
Export may also encode a copy derived at export time, such as a Section or a Mixdown,
without caching it (ADR 0025).

1. `WorkspaceService.export_targets` enumerates the master, the Separation outputs, and
   every Render set, newest first. Each target carries its role, gain, semitones, Speed,
   rendered duration, scope, and suggested Windows-safe base name. A non-100% Speed
   appends `NNpct` after the pitch suffix, so `Song - Vocals +3st 90pct.flac` never
   collides with the 100% name. A Section export appends the boundaries after role, pitch,
   and Speed, as `Song - Vocals +3st 90pct [0m45.250s-1m10.000s].flac`.
2. The native save dialog returns an absolute path; `NativeSaveDialog` repairs a known
   audio extension to the selected format but never reinterprets a wrong extension as a
   format request. In a single Section export the suggested name is editable and carries
   the Section suffix; a batch applies the suffix to every item.
3. The Job re-resolves the target against the current manifests with hash verification,
   probes its duration, checks free space against the WAV-24 worst case, and requires the
   destination directory to exist and be writable. A Section is validated against the
   probed duration before anything is staged; free space uses the Section's length, not
   the whole target. A recorded duration that rounds one sample past the real end clamps
   that sample rather than rejecting the Section.
4. FFmpeg encodes into `staging/<job_id>/export.<ext>` as WAV 24, FLAC 24, or MP3 320.
   For a Section it cuts with `atrim` and resets the timestamps before applying the set's
   Presentation gain and any normalization gain, so neither is baked into the discarded
   material. Tags and cover art come from the Source record; WAV carries only the INFO
   subset that FFmpeg persists.
5. The encoded file is copied to `<final-name>.partial` at the destination, `fsync`ed,
   and renamed with collision handling. Every handled failure or cancel removes the
   partial; a hard crash is the one documented exception.

Every Export sheet mode offers an optional **Peak normalize** choice, off by default and
remembered per Track for the session. It scales the Export's selection so its loudest
sample reaches −1 dBFS, the same sample-peak target as Presentation gain. A single
Export and a Mixdown scale their one file; a Batch export applies one gain to the whole
Artifact set, preserving the balance between its files. The measurement is taken against
the exact audio the Export writes: after the Section cut and after the set's Presentation
gain. The encoder then applies the Artifact set's Presentation gain and the normalization
gain in one pass, so the Presentation gain is never applied twice; a hot file whose
Presentation gain already reached the target records a normalization gain of 0 and is
written unchanged. The Job reports a Measuring peak stage before encoding; a Section
Batch export, and a full-file batch whose manifest has no recorded peak, reports
Measuring peaks for its pre-pass. A silent selection is written unchanged, with a null
measured peak and a normalization gain of 0.
Peak normalize applies only to the derived copy: no Artifact, Preview, Cache entry, or Save
original file changes. The target is sample peak, not true peak; MP3 can decode slightly
above −1 dBFS because the target is pre-encode, and the encoder neither re-encodes nor
limits.

The export manifest records the target's role, scope, semitones, `speed_percent`, and
measured duration, plus the Section's start sample, end sample, and duration only for a
Section export. It also records `gain_db` (the set's Presentation gain), `normalization`
(`none` or `peak`), and `applied_gain_db` (`gain_db` plus the normalization gain). When
`normalization` is `peak`, it records `normalization_target_dbfs` (−1.0),
`normalization_peak_dbfs` (the measured peak after the Section cut and the set's
Presentation gain, or `null` for silence), and `normalization_gain_db`. A Mixdown adds
`target: "mixdown:<version>"`, the set's Presentation gain, the same Section block when
one is committed, and a `mixdown` block with the version, the fingerprint, each role's
gain/mute/solo, the pre-gain `sum_peak_dbfs`, the post-gain `peak_dbfs`, and `clipping`;
its `normalization`
is `peak` when the option is on. A Section export validates WAV and FLAC to one sample;
MP3 keeps one encoder-frame of tolerance and its LAME/Info gapless metadata. The general
50 ms tolerance applies only to full exports. The UI shows success or the coded failure;
it never reads the cache store directly.

#### Batch Export

A batch exports every output of one Artifact set — the version tab the Outputs card shows,
never the Original — in one format and to one existing folder. It is **one `EXPORT_BATCH`
Job**, not N Export Jobs (ADR 0016), so the Job bar shows aggregate progress, Cancel stops
the whole batch, and the runner records one identity and one history entry.

1. `WorkspaceService.export_batch_targets` plans the active version in card order:
   Vocals, Instrumental, Drums, Bass, Guitar and Piano when the set has them, Other.
   A two-output Separation exports two files; a four-Stem set exports five; a
   Six stems set exports seven; a stems Render exports every member its manifest
   recorded, at the set's rendered length. The master and other versions are never
   mixed in.
2. `NativeFolderDialog` returns a trusted absolute existing directory. The sheet shows it
   with a "Choose folder…" action and remembers it as the preferred export directory; the
   Job still never creates a directory.
3. The batch probes each planned target once, sums those rendered durations into a single
   WAV-24 estimate, and checks free space before writing the first file. A Section batch
   validates the same span against every target and sums the Section's length instead; a
   target shorter than the Section is an item-level failure. Each item keeps its own
   free-space check as a backstop.
4. The wrapper runs `run_export_job` per item with the same Section, mapping item progress
   into one aggregate fraction. Each item's Windows-safe base name carries its non-100%
   Speed as `NNpct` and any Section suffix; the ` (2)` collision sequence applies flat in
   the chosen folder, so nothing is overwritten.
5. Every item outcome is written to a lock-guarded `ExportService` record as it finishes.
   The runner's `result_keys` are only recorded on success, so they cannot carry the list.
6. An item-level failure is recorded and the rest continue; after the loop the batch fails
   with the first failure's code and a count context. A destination-level failure (disk
   full or write failure) stops the batch and marks the rest not exported. Cancel removes
   the current partial, keeps written files, and marks the rest not exported.
7. The results bar lists every item as written, failed with its coded copy, or not
   exported. Failed-only Retry and not-written-only "Export remaining N" resubmit a subset
   to the same folder and format with the captured Section, so completing a failed or
   cancelled batch never creates duplicate ` (2)` files or moves the boundaries.
8. With Peak normalize on, the batch applies one shared normalization gain. A full-file
   batch derives the post-gain peak from the Artifact set's recorded `peak_dbfs` and
   skips the measurement pass; when the manifest has no recorded peak, the Job measures
   every resolvable output in the full plan before item 1, under the Measuring peaks
   stage, and a measurement failure aborts retryably before item 1. A Section batch
   always measures every resolvable output's Section in the full plan before item 1,
   under the same stage, because the recorded peak describes whole files. A subset retry
   passes the subset as `targets` and the full plan as `plan`, so the shared gain is
   recomputed from the whole set and the already-written and retried files keep one
   balance. Each item's manifest records the shared `normalization_peak_dbfs`,
   `normalization_gain_db`, and the Artifact set's `gain_db` (its Presentation gain);
   that Presentation gain is never frozen into the retry spec.

#### Section export

The Export sheet's Section mode is the same single and batch Export Jobs with one optional
Section captured at submit time. It shows the target, the in/out/length to the
millisecond, and either This output or All outputs in this version when the version has
batch targets. A single Section export may write the Original master or any Render output;
a batch never adds the master and never mixes versions. The Mixer is ignored: the Job
reads the selected dry Artifact and the Artifact set's presentation gain only. Peak
normalize applies to both single and batch Section exports: a single Section export
measures the cut span after the set's Presentation gain, while a Section batch measures
every resolvable output's Section in the full plan and applies the loudest Section's gain
to all items, so the batch stays a balanced set. Section mode never offers Save original.
The sheet's format memory, destination dialog, free-space check, progress, cancel, Retry,
and history are the existing Export surfaces; editing or clearing the session Section
after submission cannot change a queued Job.

#### Mixdown

A Mixdown is an Export of the stereo sum of one Stem-bearing Output version's Stems
under one frozen Mixer state, written as one file. It is **one `EXPORT` Job**, not a new
Job kind, and it is always exactly one file — never a batch (ADR
[0025](docs/adr/0025-export-may-derive-a-copy-at-export-time.md)).

1. The sheet freezes a `MixdownSnapshot` before it submits: the Track and Source, the
   Output version and its title, its Pitch and Speed, the input set's fingerprint, the
   duration, each mixed role's Mixer gain/mute/solo, and the optional Section. The Job
   identity carries the fingerprint, every channel's controls, the format, the
   destination, the Section boundaries, and the chosen name, so two balances never
   dedupe while an identical repeat may.
2. `resolve_mix_source` yields the version's masters: the current Separation for the
   Original, or a committed Stems Render of the same Source. Both the Preview service
   and the Job call it. The fingerprint hashes the version key, the Presentation gain,
   and each mixed role's recorded SHA-256, so a re-Separation that lands after the
   Mixdown was queued changes it. The Job re-resolves at start and fails
   `export.mixdown_source_changed`, writing nothing, when the fingerprint moved. An
   empty audible set is refused with `export.mixdown_silent` before a Job exists.
3. The render is two stages. Stage one runs the shared mix graph with the Mixer gains
   before the sum and the Presentation gain at 0 dB, into
   `staging/<job_id>/mixdown.flac` — or `.wav` when the post-gain peak is above full
   scale. Stage two feeds that file through the Export encoder, which cuts the Section
   if one is committed, applies the set's Presentation gain and the optional
   normalization gain once after the cut, and encodes WAV 24, FLAC 24, or MP3 320 with
   the Source's tags and its cover where the format carries one. Stage one passes the
   Presentation gain as a deferred gain: it is never applied or measured there, but the
   FLAC-versus-float-WAV choice uses the louder of the staged peak and the post-gain peak,
   so neither an already hot sum nor a later gain is written into a clamping FLAC. The
   staging mix is never the Preview's temporary file.
4. With Peak normalize off, nothing normalises or limits: the Job records the pre-gain sum
   peak, the post-gain peak, and `clipping`, and the encoder handles the over-scale
   samples: WAV 24 and FLAC 24 saturate at full scale, while the MP3 encoder preserves the
   overshoot in this build and the decoded peak can read above 0 dBFS. With the option
   on, a full-file Mixdown reuses stage one's post-gain sum peak and a Section Mixdown
   measures the staged Section after the Artifact set's Presentation gain, because the
   whole-version peak does not describe the span written. The manifest then records
   `normalization: "peak"` with the measured peak and the normalization gain, and the
   encoder applies the gain once, so the written copy reaches −1 dBFS sample peak
   instead of clipping. The recorded
   `sum_peak_dbfs`, `peak_dbfs`, and `clipping` describe the whole-version mix measured at
   stage one, not the Section span, and the recorded `section` block identifies the span
   actually written. The sheet hides the Clipping warning when the option is on and shows
   a neutral note that the mixdown is brought to −1 dBFS; with it off, the warning
   remains.
5. Free space is checked for both stages: the staging volume against
   `free_space_requirement(estimate_render_bytes(duration))`, a float-WAV staging mix
   worst case with the 1 GiB floor, and the destination against the WAV-24 export
   estimate with no floor. Both the staging mix and the staged export live under
   `staging/<job_id>/`, never under `tmp/`, and are discarded on success, failure, and
   cancel. The destination partial follows the Export rule.
6. The Job reports Mixing, Encoding, Tagging, and Writing; a Section Mixdown with Peak
   normalize on also reports Measuring peak before Encoding. `Mixdown` occupies the output
   slot of the filename after role, Pitch, and Speed (`Song - Mixdown +3st 90pct.flac`),
   and a committed Section appends its boundaries. Tags and cover come from the Source
   record; WAV carries only the INFO subset. Cancel removes the staging mix and any
   destination partial; Retry resubmits the frozen snapshot to the same destination, and
   "Choose another location…" reopens the sheet with that snapshot rather than
   re-freezing the Mixer. No `tmp/` file, cache entry, or Artifact manifest survives.

The null tests against the Original and the Instrumental, clipping in all three formats,
the Preview/export level match, the all-muted refusal, and the 30-minute staging cost are
in [the Mixdown export verification record](docs/verification/mixdown-export.md).

#### Save original

Save original is a sibling of Export, not an Export format (ADR 0017). It copies a local
Source's Native file — the untouched file the Import cached — byte for byte to a
user-chosen destination. It never probes, decodes, encodes, rewrites tags, applies gain,
resamples, or downmixes.

1. The single-mode Export sheet shows the Imported file block only on the Original target
   of a local Source. A YouTube Source is refused because its native file is the
   downloaded container, not a file the user supplied. The block is never shown in
   Section mode: a Section is an Export derivation, and Save original copies bytes that
   no Section can select.
2. `WorkspaceService.imported_file` reads the manifest's `native` entry for the block's
   extension and size without hashing or probing. `submit_save_original` runs the
   local-only guard before it queues anything.
3. The Job re-reads the manifest, verifies the recorded size, checks free space against
   the Native file's own size, and copies to a destination `.partial` while hashing. The
   recorded SHA-256 must match or the partial is removed and the Job fails
   `export.original_unavailable`/`changed`.
4. The partial is `fsync`ed and renamed with the same collision handling as Export. A
   missing manifest, native role, or file is `.../missing`; cancellation removes the
   partial. The result carries the path, size, and SHA-256.
5. Retry reuses the same destination; "Choose another location…" reopens the native save
   dialog. The batch sheet never includes Save original.

### 6.8 Cancellation and shutdown

`CancelToken` wraps a `threading.Event` and raises `JobCancelled` at checkpoints. It
lives in `domain.cancellation` because engine adapters take it and `engines` must not
import `jobs`.

- The runner cancels a queued Job by dropping it and marking it cancelled. A running Job
  has its token set; the Job observes it at the next checkpoint.
- Engine adapters check the token around every external call. FFmpeg and Rubber Band
  processes are terminated, and their partial outputs are removed.
- The Separation engine closes the child's stdin, which the worker treats as a stop
  request, then terminates the process tree after a two-second grace period.
- On shutdown, `runner.stop()` cancels the active Job and queued Jobs, joins the thread
  with a five-second timeout, and logs if it is still alive. Settings are saved
  afterwards; a settings write failure is logged, not raised.
- Every pipeline function discards `staging/<job_id>/` on an exception, including
  cancellation, before the exception leaves. Export, Mixdown, and Save original also
  remove the destination partial.
- The window has no close veto: closing it ends the app immediately, and the runner stop
  is the last chance to clean the active Job's staging.

### 6.9 Recovery

Startup recovery is a sweep, not a resume.

| On restart | Behaviour |
|---|---|
| `staging/<job_id>/` | Deleted. A Job that was mid-write is simply re-run. |
| `tmp/` children | Deleted. |
| `*.partial*` under `sources/` and `renders/` | Deleted. Partials are never playable or exported. |
| `.*.old-*` replacement residue | Deleted. A crashed replacement leaves the aside directory behind. |
| Committed Sources, Separations, and Renders | Kept. Manifests are the source of truth; a set with an invalid manifest is treated as absent, not deleted. |
| Settings, recent list, Restore record, model weights | Kept. The model download's own `.partial` is kept and resumed, not swept. |
| Open Workspace | Empty. The Workspace is session-scoped; the cache is not. The Restore offer may re-add the Tracks most recently open after the sweep and cap. |
| Job history | Empty. The runner's in-memory history is gone. |
| Job logs | Pruned to the newest 20 and seven days by the runner's retention sweep. |

If the sweep deleted anything, the page shows a recovery banner; otherwise the launch is
silent. A crash cannot leave a stale instance lock because the OS drops the advisory lock
when the process exits. The cache is never treated as garbage just because no Track
references it.

### 6.10 Restore

Restore is an offer, not automatic persistence. The Workspace still starts empty, and the
Tracks most recently open are described by one additive record in `settings.json`: per
Track a Source id, the selected Output version key (`original` or a Render key), and its
rail position, capped at 50. The record is a projection of the Workspace and is rewritten
as a whole on every add, Remove, Output-version change, and fallback to Original. It stores
no audio, names, folders, tags, search, or Mixer state, and it is never a live cache
reference.

At page build, when the Workspace is empty and the process has not dismissed the offer,
the page calls `WorkspaceService.restore_offer`. Validation is metadata-only and runs
after `sweep_stale()` and `enforce_cache_cap()`, so an entry evicted by the cap is already
gone. Each entry is checked with `ArtifactStore.find_source`; a missing or corrupt Source
is pruned, the survivors are renumbered and written back, and the offer lists them newest
first with the Track title, origin kind, and selected version key; the modal itself shows
only the checkbox, title, and origin icon. A missing cache root
or `sources/` directory means the cache is unreadable rather than empty: the offer is
unavailable and the record is left intact. A malformed record field or entry reads as
absent without corrupt-settings recovery. A selected Render is not validated at offer
time.

The launch modal lists one checkbox per Track, all checked. **Restore selected** opens the
chosen Tracks in recorded rail order through `RestoreService`; each Source is rebuilt with
`source_from_artifact` from its committed `source.json` and each selected Render is resolved
from its committed manifest. A restored Track is retained and its Source and selected
Render `.used` markers are touched. No Job is submitted, no origin file or URL is read, no
network call is made, and no Recent entry is written, so a moved local file and an offline
YouTube Source both reopen from the cache. A selected Render whose manifest or Source no
longer resolves opens Original and the record is healed to `original`; every other version
switch and fallback also writes the effective key. The record is re-projected from the
resulting Workspace, so a partial Restore keeps only the Tracks that opened; the page shows
a warning toast with the skipped count, while a full success shows no toast. The newest
chosen Track is selected in the detail pane.

**Not now**, the close control, Escape, and the backdrop all dismiss the offer for the
process and keep the record; a page reload does not re-ask. The modal's quiet **Clear
list** clears only the record, closes to the normal empty state, and toasts; cached audio,
Recent files, and user files are untouched. Settings → Storage has the same action in a
**Restore list** row after Clear recent files: it shows the recorded count and "from last
time" hint, or "Nothing to restore" with a disabled Clear when empty, and it never
re-validates or scans manifests. Clear cache deletes every non-live set and then prunes
the record to the Sources that survived. Remove is unchanged: it deletes the Source
subtree and its renders when nothing else uses them, and the record never prevents that
deletion.

## 7. Deployment View

### 7.1 Bundle shapes

Two onedir Bundle trees produce five user-facing distribution files.

| Asset | Platform | Shape | What it carries |
|---|---|---|---|
| `StemForge-<ver>-linux-x86_64.tar.gz` | Linux | Primary portable Bundle | Frozen launcher, `_internal/`, `vendor/`, `LICENSES/`, licence and notice files, `run.sh`. |
| `StemForge-<ver>-linux-x86_64.tar.zst` | Linux | Same tree, zstd-compressed | Identical payload; a smaller download for hosts with `zstd`. |
| `StemForge-<ver>-linux-x86_64.AppImage` | Linux | Thin wrapper | The same onedir tree at `usr/lib/stemforge`, `AppRun`, a desktop entry, and a symlink; no GTK, WebKitGTK, or GStreamer. |
| `StemForge-<ver>-win64-portable.zip` | Windows | Portable Bundle | Frozen launcher, `_internal/`, `vendor/`, licence tree, `README.txt`, and the WebView2 bootstrapper. |
| `StemForge-<ver>-win64-setup.exe` | Windows | Per-user installer (Inno Setup) | The same tree plus the bootstrapper as a `dontcopy` file; per-user install, no administrator rights. |

Both trees share the same layout rule (ADR
[0010](docs/adr/0010-vendored-binaries-live-outside-the-frozen-payload.md)): `vendor/`
and the licence tree sit beside `_internal/`, never inside it. The Windows tree is the
same minus `run.sh`, with `StemForge.exe` and `README.txt`. The runtime locale
catalogues under `stemforge/i18n/catalogs/` ship inside `_internal/` in both trees
because the UI runs on Windows; Windows installer messages and its language files
remain out of scope (ADR
[0018](docs/adr/0018-user-visible-copy-resolves-through-one-locale-catalog.md)).

```text
StemForge-<ver>-linux-x86_64/
├── StemForge
├── _internal/                CPython, torch, Demucs, NiceGUI, yt-dlp, assets
├── vendor/{ffmpeg,deno,rubberband}/
├── LICENSES/                 third-party licence texts
└── LICENSE, THIRD_PARTY_NOTICES.md, SOURCE_OFFER.md, run.sh, README.md
```

### 7.2 Build and release flow

```mermaid
flowchart LR
    src["Tagged source checkout"]
    lin["Linux onedir and Bundle root"]
    win["Windows onedir and Bundle root"]

    src --> lin
    src --> win
    lin --> tgz["tar.gz (primary)"]
    lin --> tzst["tar.zst"]
    lin --> appimg["thin AppImage"]
    win --> zip["portable ZIP"]
    win --> setup["per-user setup.exe"]
    tgz & tzst & appimg & zip & setup --> sums["SHA256SUMS"]
    src --> srcs["source archive"]
    src --> third["third-party sources"]
```

Linux also verifies the payload before compressing it: `verify_bundle.py` walks the
Bundle root, checks the vendor lock, the licence tree, the torch trim, and the size
budgets. The tar archives are deterministic (`SOURCE_DATE_EPOCH`, sorted members,
numeric owner). The AppImage uses a pinned `appimagetool` and type-2 runtime from
[`packaging/linux/appimage.lock.json`](packaging/linux/appimage.lock.json).

### 7.3 Vendor binaries and their licences

The vendor tree is pinned by [`packaging/vendor.lock.json`](packaging/vendor.lock.json):
per target, it records the archive URL, size, SHA-256, the files to extract, and each
extracted file's hash. `scripts/vendor-fetch.sh` (and the PowerShell equivalent) verifies
before use. Preflight additionally runs each tool and compares its reported version with
the lock. Archives whose upstream may prune or rotate (the FFmpeg-Builds build and the
WebView2 bootstrapper) are served from project-controlled release mirrors, with the
original download preserved as `upstream_url` in the lock. `scripts/check_pins.py`
cold-downloads every pinned vendor, AppImage, WebView2, and model artifact and verifies
its size and SHA-256; the weekly `pins.yml` workflow runs it and opens an issue on
failure. The weekly `release-rehearsal.yml` workflow runs the release-only licence,
release-notes, and third-party source-bundle path on the project interpreter without
touching a GitHub Release.

| Tool | Version | Licence | Notes |
|---|---|---|---|
| FFmpeg and ffprobe | `n9.1-55-g7b14643730` | GPL-3.0-or-later | Mirrored static GPL build from FFmpeg-Builds; the build configuration is recorded in `LICENSES/ffmpeg/BUILDINFO.txt`. |
| Rubber Band | 4.0.0 | GPL-2.0-or-later | CLI built from the pinned tag. |
| libsndfile | 1.2.2 | LGPL-2.1-or-later | Co-located with Rubber Band; the Linux loader needs `LD_LIBRARY_PATH` or the `$ORIGIN` rpath. |
| Deno | 2.9.8 | MIT | JavaScript runtime for yt-dlp's EJS support. |

Each component keeps its own licence and notice. `THIRD_PARTY_NOTICES.md` lists every
Python package, native component, and vendor archive with versions, licences, and
sources; `LICENSES/` holds the full texts. PyGObject is a Python wheel inside `_internal/`
rather than a vendor binary, and its notice is generated with the Python packages.

### 7.4 Model weights

The Separation models are separate downloads, not part of any Bundle (ADR
[0009](docs/adr/0009-demucs-weights-are-downloaded-not-bundled.md)). The pin lives in
`src/stemforge/models/models.lock.json`, schema 2: each model declares its Stem roles and
one or more weight files, and every file carries a bare filename, size, SHA-256, download
URL, source URL, and — for a bag member — the Stem it is designated to produce. A model's
total size is the sum of its files.

The durable layout under the data root is `<data>/models/<model>/<filename>` with one
`<filename>.partial` per file, and the marker `<data>/models/installed/<model>.json`.
The install Job appends to each partial with a `Range: bytes=<size>-` request when a
previous attempt left data, hashes while streaming, requires the pinned size and SHA-256,
and promotes each file with one `os.replace`. The marker is written once, after every
file verifies, and records every file's hash. A short partial stays for the next attempt;
a complete-but-wrong file is discarded. Before every Separation the store re-hashes every
file; a mismatch deletes that file and the model's marker, leaving other models verified.

The Settings dialog lists each pinned model with its installed state and the installed and
all-pin totals. An absent model can be downloaded ahead of a Separation through the same
install Job; an installed model's weights can be removed synchronously. Removal deletes
that model's weight files, partial downloads, and marker but never committed Stems or
Separations, and it is refused while a Job is queued or running.

### 7.5 Host dependencies and fallback

On Linux the Bundle does not carry GTK 3, WebKitGTK 4.1, Soup 3, GStreamer, or the C++
runtime. `run.sh` runs `--preflight --quiet` first:

- exit 3 (native window unavailable) or exit 4 (Preview unavailable) starts browser mode
  and prints the URL; every other non-zero exit stops the launch, so a damaged Bundle is
  not hidden behind a fallback; `STEMFORGE_BROWSER=1` skips the native probe entirely.

Browser mode serves the same page on `http://127.0.0.1:8080`. The window configuration
sets `WEBKIT_DISABLE_DMABUF_RENDERER=1` by default on Linux to keep WebKitGTK off
the DMABUF path that paints a blank view on NVIDIA/X11 (WebKitGTK 2.52+); an
explicit user value wins. See
[ADR-0015](docs/adr/0015-linux-disables-the-webkit-dmabuf-renderer.md) and
[the verification record](docs/verification/linux-white-window.md).

### 7.6 Writable data

All runtime writes go through `AppPaths`. The six roots are created with mode `0700`;
construction never touches disk.

| Root | Linux default | Windows default | Contents |
|---|---|---|---|
| `data` | `~/.local/share/stemforge` | `%LOCALAPPDATA%\StemForge` | Model store, webview storage. |
| `cache` | `~/.cache/stemforge` | `%LOCALAPPDATA%\StemForge\Cache` | Sources, renders, staging, tmp, yt-dlp cache, eviction journal. |
| `logs` | `~/.local/state/stemforge/log` | `%LOCALAPPDATA%\StemForge\Logs` | App log and per-Job logs. |
| `models` | `<data>/models` | `<data>\models` | Downloaded weights and the install marker. |
| `config` | `~/.config/stemforge` | `%LOCALAPPDATA%\StemForge` | `settings.json` (including the Restore record), `instance.lock`, NiceGUI storage secret. |
| `webview` | `<data>/webview` | `<data>\webview` | pywebview's persistent storage. |

`STEMFORGE_HOME` replaces every root with one portable layout:
`data/`, `config/`, `cache/`, `logs/`, with models at `data/models` and webview storage
at `data/webview`. It is intended for portable installs, testing, and CI.

### 7.7 Release assets

A release is the exact asset set, not a superset: the three Linux files
(`tar.gz`, `tar.zst`, `AppImage`), the two Windows files (`portable.zip`, `setup.exe`),
`StemForge-<ver>-src.tar.gz`, `StemForge-<ver>-third-party-sources.tar.zst`, and
`SHA256SUMS`. `scripts/verify-release.sh` checks the archives, the Bundle-root licence
tree, the vendor lock, the exact names, the size budgets, and the sums. `SHA256SUMS` is
written last and covers every other asset.

The source archive is the tagged tree; the third-party archive contains the vendor and
copyleft package sources. Every Bundle also ships `LICENSE`, `THIRD_PARTY_NOTICES.md`,
`SOURCE_OFFER.md`, and `LICENSES/`; the generated tree is checked for drift by
`scripts/generate_notices.py --check`.

## 8. Crosscutting Concepts

### 8.1 Concurrency

One `JobRunner` daemon thread owns every Job: a FIFO queue, at most one active Job, a
dedupe map keyed by `Job.identity`, and one condition variable around every state change.
Readers receive immutable `JobSnapshot` values and never hold the runner's lock while
rendering.

The UI polls `WorkspaceService.jobs()` and the active snapshot every 400 ms; there is no
event bus. The separation worker is the only second process. FFmpeg, Rubber Band, and
yt-dlp are adapters on the runner thread and never block the NiceGUI event loop.

`WorkspaceState` owns a re-entrant lock for the Workspace; `JobLedger` uses it to record
which Track or Source owns each Job, so Remove can cancel the right work before deleting
cache. The artifact store has its own lock, and the two are never nested.

### 8.2 Errors and copy

`StemForgeError` is the only exception type the UI sees: a stable dotted `code`, a
log-only `message`, `retryable`, `detail`, and structured `context`. `JobCancelled` is the
cancellation subclass. The taxonomy groups codes by subsystem: `import.*`, `decode.*`,
`separation.*`, `pitch.*`, `media.*`, `export.*`, `logging.*`, `storage.*`, `internal.*`,
`preflight.*`, `playback.*`, and `licensing.*`.

The English catalogue in `stemforge/i18n/catalogs/en.json` is the only source of
user-visible copy; `ro.json` mirrors every key and English is the per-key fallback.
Page and component copy, error headlines and actions, Job stage and detail codes,
preflight dialog chrome, consent notices, and About summaries resolve at render time
through flat semantic message IDs. `ui/formatting.py` maps `(code, reason)` to catalogue
keys and composes the dynamic sentences (duration, folder, required and free space,
path); it owns no prose. An unknown code from a newer worker falls back to
`internal.unexpected`. A degraded capability is announced, never silent. Application
and pipeline views carry a stable `LabelRef` (catalogue key plus template context);
`domain/display.py` owns those codes and the UI resolves them at render time.

Job snapshots carry `CodedText` for stage and detail: the English text stays available
to logs, the diagnostics report, and the headless CLI, while the stable code and
template context drive rendering. The UI prefers the code and uses the English text
only when a code is unknown. Exported filenames still use the English
role labels in `pipeline/export_names.py`, so translating the interface never changes a
filename. The Interface language is a `system`/`en`/`ro` preference resolved at startup;
selecting one persists it, swaps the process translator, aligns NiceGUI's framework
language and the page's `lang` attribute, and reloads the page while the Workspace and
Jobs live in the application service.

The English-only boundary is explicit: logs, the diagnostics report body, preflight
report messages, CLI output (including `--preflight` stdout while the native dialog stays
translated), internal identifiers, exported filenames and audio tags, native file-dialog
filter descriptions, and licence documents. Preflight/fatal dialog chrome, consent notices, About summaries,
Job labels, and page copy are translated. `tests/unit/test_copy_policy.py` fails on an
inline literal at a page, component, or preflight-chrome sink, on a catalogue key missing
from either locale, on a formatting copy constant, and on a glossary synonym, cedilla,
or term-table violation. `docs/i18n/ro/terms.md` records the approved Romanian
renderings, and `CODING_STANDARDS.md` records the judgement calls around the rule.

Retryability is a property of the failure, not a guess by the UI: a download, a missing
file, or a cache-full condition is retryable; malformed input or a licence refusal is not.
A failed Job keeps its code, detail, context, and Job-log path for diagnostics.

### 8.3 Logging and diagnostics

The app logger `stemforge` writes `<logs>/stemforge.log` with a 2 MiB cap and three
backups; `STEMFORGE_LOG_LEVEL` sets the level. Each Job gets a capped 10 MiB log at
`logs/jobs/<UTC stamp>-<job_id>.log`, created on start, closed on finish, and pruned to
the newest 20 and seven days on runner start. Uvicorn loggers stay at warning.

The diagnostics report is copy-only: version, Bundle kind, OS, Python, CPU, cores,
threads, RAM, free disk, the preflight summary, every writable path, cache usage and cap,
source and render counts, seven-day evictions, settings, the resolved Interface language
and its `system`/`override` source, each pinned model's name, size, and verification
state, the ten newest Jobs, the last 200 app-log lines, and the last 100 lines of one Job
log. The report body stays English. It never zips,
uploads, or writes itself; `--report PATH` is the only writer.

### 8.4 Settings and state

`SettingsStore` owns `<config>/settings.json`. Writes go through a temporary file,
`fsync`, and `os.replace`, serialised by one process lock; a corrupt document is moved
aside as `settings.corrupt-<stamp>.json` and defaults are recreated. The schema is
versioned.

The document holds the ten-entry MRU recent list, the Restore record, the last export
directory, the Export filename template, the first-run flag, the Interface language
preference, the cache cap, the preferred Separation model, the model consent (with its
notice version), the YouTube toggle, and the YouTube notice acknowledgement. A consent older
than the bundled notice version is treated as absent. An unknown or wrong-typed language
value falls back to `system` without moving the document aside; an unknown preferred model
falls back to Standard the same way.

The Restore record is an additive list of up to 50 `(source_id, version_key, position)`
entries. A missing or malformed field reads empty and a malformed entry is skipped, so
neither moves an otherwise valid document aside; the parser sorts by position and drops
duplicates, and every write renumbers the positions from zero. It is rewritten as a whole
whenever the Workspace or a selected Output version changes. It is a projection, not cache
state: the entries name Source ids and version keys only, and validation prunes an entry
whose Source no longer resolves.

Settings are separate from the Workspace: the Workspace holds Tracks for this session
only, while settings, cache, and model store survive restarts. The Restore record is the
one settings field derived from the Workspace, and it reopens Tracks only after the user
confirms the offer.

### 8.5 Cache and artifacts

The cache is a rebuildable store of imported Sources and derived Artifacts. It is not a
project library: the user can clear it, and the OS may evict it. Its layout is:

```text
<cache>/
├── sources/<source_id>/
│   ├── native.<ext>            original bytes, untouched
│   ├── canonical.wav           stereo 44.1 kHz float32
│   ├── original.mp3            192 kbit/s preview
│   ├── cover.<ext>             optional attached picture
│   ├── source.json             source manifest
│   └── stems/
│       ├── {vocals,drums,bass,other,instrumental}.wav
│       ├── {role}_preview.mp3
│       └── manifest.json
├── renders/<render_key>/
│   ├── {original | vocals,drums,bass,other,instrumental}.wav
│   ├── {role}_preview.mp3
│   └── manifest.json
├── staging/<job_id>/           one Job's uncommitted output, including a Mixdown's mix
├── tmp/
│   └── mix-<digest>.<flac|wav>  temporary Mixer Preview, swept on startup
├── deno/, yt-dlp/              tool caches
└── evictions.jsonl             append-only LRU journal
```

Every manifest is schema-versioned, written last, and carries paths relative to its own
directory. Lookup validates the manifest, file existence, and recorded sizes; a SHA-256
is checked only by a deep verification (`verify_hashes=True`) or on commit, so a UI
refresh never reads hundreds of megabytes of audio.

The cache cap is 8 GiB by default and counts `sources/` and `renders/` only. A Job
reserves an output estimate sized from the rendered duration — a 90% Render reserves the
longer slowed output — before staging: `enforce_cap(estimate)` evicts whole non-live sets
oldest-first until `usage + estimate <= cap`, and raises `storage.cache_full` when
everything left is live. A live Source protects every Render whose manifest names it.
Eviction appends to `evictions.jsonl` and never touches the model store or the open
Workspace.

The Restore record is not part of the cache and never pins it. A record entry holds only a
Source id and an Output version key; a missing Source is pruned rather than kept alive.
Remove still releases the session reference and deletes the Source subtree and its renders
when nothing else uses them, and the record is rewritten without the removed Track.
Clearing the record deletes no cached audio. Clear cache deletes every non-live Source and
Render set and then prunes the record to the Sources that survived, so the next launch
offers none of the deleted Sources.

The Mixer's temporary mix is the one audio file under `tmp/`: a derived Preview with no
manifest, no cache entry, and no Export. It is deleted when the Mixer state, Output
version, or Track changes, when the source turns off, and by the startup sweep. `tmp/` is
excluded from `usage_bytes()`, so the file never counts against the cache cap. A Mixdown
never stages under `tmp/`: its staging mix and its staged export live in
`staging/<job_id>/`, which the Job discards on success, failure, and cancel.

Partial rules are uniform: a decoder, encoder, pitch engine, or Export writes a
`.partial` file and renames it after validation. Partials are never played, exported, or
counted as cached audio, and they do not survive a restart.

### 8.6 Licensing

StemForge is released under GPL-3.0-only. Every distributed binary carries the full
licence, the third-party notices, the written source offer, and the `LICENSES/` tree; the
release page carries the tagged Corresponding Source and the third-party source archive.

`scripts/generate_notices.py` is the only writer of `LICENSE`, `THIRD_PARTY_NOTICES.md`,
`SOURCE_OFFER.md`, and `LICENSES/`. Its inputs are `uv.lock`, the build environment's
`*.dist-info`, the curated manifests, the vendor lock, and `packaging/release.toml`.
`--check` compares byte-for-byte; `--check-release` refuses a tag while any URL is a
placeholder. The weights are excluded from the licence tree, and the vendor binaries keep
their own licences (FFmpeg GPL, Rubber Band GPL, libsndfile LGPL, Deno MIT), which is why
their texts sit beside the Bundle rather than inside the frozen payload.

### 8.7 Security posture

The localhost server is trusted (ADR
[0005](docs/adr/0005-localhost-server-is-trusted.md)). NiceGUI native mode serves the real
UI from `http://127.0.0.1:<random port>`; an authentication handshake would protect a
single-user desktop app from its own user. Browser mode binds explicitly to localhost,
disables FastAPI docs and endpoint documentation, and relies on the OS user boundary.

The one media route mounts the cache root read-only. It serves full files and single
`bytes=N-` or `bytes=N-M` ranges, returns 404 for traversal, symlink escapes, directories,
and missing files, and 416 for suffix, multi-range, malformed, or unsatisfiable requests.
MP3 previews and the Mixer's temporary FLAC/WAV mix are referenced by the page, and the
route resolves against the real cache root so a symlink cannot escape it. Its content
type follows the file suffix (`.mp3` → `audio/mpeg`, `.flac` → `audio/flac`, `.wav` →
`audio/wav`) and keeps `audio/mpeg` as the fallback.

There is no telemetry and no upload. Network access exists only for the consented model
download and a YouTube import the user submits. The adapter is cookie-free, pinned, and
one-video-only; playlists, channels, search pages, age-gated content, and live streams are
refused with distinct codes. Native dialogs accept only absolute paths; `C:\fakepath\…`
and `file://` URLs are rejected.

### 8.8 Import contracts

`lint-imports` runs in `scripts/check.sh` and CI. It enforces the layers and the three
forbidden contracts described in section 5.1. The UI imports `stemforge.application`,
`stemforge.integration`, `stemforge.domain`, and `stemforge.errors`, and it imports the
facade and view types from the package rather than from `application.service`,
`application.state`, `application.views`, `application.renders`, `application.identity`,
or `application.collaborators`. It never imports engines, workers, pipeline, jobs, or
platform. A worker imports only `worker_protocol`, `platform`, `errors`, and the standard
library; torch and Demucs are imported inside `run()`.

### 8.9 Design tokens

The visual root is `src/stemforge/ui/theme.py`: the shell palette, compact control
geometry, Quasar semantic-colour overrides, and the embedded brand assets. `ui/page.py`
builds `SHELL_CSS` from `theme.TOKENS_CSS`; every rule consumes a token, so the palette
cannot drift into a second copy. The page applies the palette once per client before it
builds the shell, which keeps Quasar's default blue off every default-coloured control.

[`DESIGN.md`](DESIGN.md) is the agent-facing account of that language: palette, type,
component patterns, and layout. `tests/unit/test_design_doc.py` keeps its token table
equal to `theme.TOKENS_CSS` and rejects a hex value outside it, so the document cannot
drift from the visual root.

Formatting, labels, and error copy are separate: the locale catalogues own user-facing
prose, `ui/formatting.py` owns formatting helpers, the error-copy mapping, dynamic
sentence composition, and display-code realisation, `ui/failure.py` owns the shared
failure payload, and `ui/toast.py` owns the notification shape. A new card reuses those
modules rather than declaring its own colours or copy.

## 9. Architecture Decisions

Decisions live in [`docs/adr/`](docs/adr/): one file per decision, numbered
`NNNN-decision-in-a-few-words.md`, with front matter `status: accepted`. Read the ADRs
that touch the area you are changing; each records the context, the decision, and its
consequences.

## 10. Quality Requirements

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

## 11. Risks and Technical Debt

| Risk | Effect | Current mitigation |
|---|---|---|
| One Job at a time | A fast Export queues behind a long Separation. | Accepted for predictable cache and worker behaviour; the UI shows queue state and a cancel button. |
| UI polling | Progress can lag by up to 400 ms and every refresh reads snapshots. | Snapshots are immutable and cheap; manifest lookups stay metadata-only. |
| Beta packaging | Linux and Windows builds are recent, unsigned, and large. | Size budgets, `verify_bundle.py`, smoke tests, and an exact release asset set. |
| Unsigned Windows build | SmartScreen warns on first run. | Published SHA-256 sums and an explicit unsigned-build note. |
| Model-weights licence | The weights have no granted licence and are likely non-commercial. | Separate consent, separate download, pinned revision and SHA-256, never redistributed. |
| Thin AppImage | It does not run without host GTK, WebKitGTK, GStreamer, and FUSE 2. | The tarball is primary; `run.sh` falls back to browser mode; the packaging notes say so. |
| NVIDIA/WebKitGTK rendering | WebKitGTK 2.52+ can paint a blank view on NVIDIA/X11. | `WEBKIT_DISABLE_DMABUF_RENDERER=1` by default, with a user override and a documented CPU-rendering fallback; still required on WebKitGTK 2.54.3 with the 470 driver, per [the verification record](docs/verification/linux-white-window.md). |
| YouTube extractor drift | A YouTube change breaks import until a release updates the pinned yt-dlp. | Exact version pins and a classified extractor-outdated error. |
| No crash reporting | A hard crash leaves only the startup recovery banner and local logs. | Copy-only diagnostics and per-Job logs; nothing is uploaded. |
| 30-minute Mixdown staging | The staging mix is the largest new disk write: a hot 30-minute stereo float-WAV file is about 635 MB, sitting beside the staged export. | The Job checks the staging volume against `estimate_render_bytes` (the float-WAV worst case) plus the 1 GiB floor before mixing; a shortfall is `storage.disk_full` and leaves no destination file. |
| Queued Mixdown after a re-Separation | The frozen fingerprint no longer matches, so the Job fails `export.mixdown_source_changed` and writes nothing. | The action is disabled while a Separation is active or queued; the failure copy tells the user to reopen the sheet and freeze the current Stems. |
| Clipping warning depends on the Preview | The sheet warns from the last measured post-gain Preview peak; with Preview degraded or never rendered it shows no warning, even when the sum clips. | The Job always measures the sum and records both peaks and `clipping` in the export log; the warning is advisory and never blocks. |
| MP3 over-scale output | WAV 24 and FLAC 24 saturate at full scale, but the MP3 encoder can preserve a hot sum, so the decoded peak can read above 0 dBFS and players may clamp or distort. | The Clipping warning and the log's post-gain `peak_dbfs` report the condition while Peak normalize is off; with it on, the written copy is brought to −1 dBFS sample peak, but a decoded MP3 can still read slightly above the target because the gain is pre-encode. |
| Restore offer cost on a cold cache | The first page build validates up to 50 Sources before the modal appears. | Validation is metadata-only and runs after the sweep and cap; the measured probe cache took 2.4 ms at 10 Sources and 12.5 ms at 50 on the verification host ([record](docs/verification/restore.md)). |

Known gaps, stated as current limits:

- There is no concurrent Job execution, Job resume after a crash, code signing, automatic
  updater, or crash reporter.
- Loudness normalisation, true-peak limiting, dynamic limiting, and per-stem
  normalisation are deliberately absent; Peak normalize is the one explicit Export-time
  sample-peak choice, and it never normalises an Artifact, Preview, or Cache. Multichannel
  audio is downmixed to stereo, and a pass-through Export inherits the 44.1 kHz canonical
  rate.
- The thin AppImage is not a "download and run on any distribution" promise.
- The cache can fill the disk; the user must Remove a Track or Clear cached audio.

## 12. Glossary

The shared vocabulary lives in [`GLOSSARY.md`](GLOSSARY.md). Use it as written: Track,
Stem, Instrumental, Separation, Pitch shift, Speed, Render, Render set, Export, Mixdown,
Preview, Artifact, Job, Cache, Workspace, Source, Partial.
