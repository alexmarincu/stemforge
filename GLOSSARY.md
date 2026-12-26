# Warblekit Glossary

The shared vocabulary for Warblekit. Definitions are conceptual; implementation details belong in ADRs and tickets.

## A/B

The comparison between a Track's Original and its newest Render at 100% Speed. Switching sides changes the active Output version, so a Section and the Mixer source do not carry across.

## Accessibility

The property that every control has an accessible name, role, and state; that focus order follows the visual layout and focus is always visible; that shipped text clears WCAG AA; that every core flow works with the keyboard alone; that Job state changes are announced at meaningful boundaries; and that reduced-motion preferences are honoured. Every control owns it; it is not a mode or a later sweep.

_Avoid_: a11y (in user-visible copy)

## Artifact

A rendered audio output derived from a Track: a version shifted in pitch, Speed, or both, a Stem, or an export candidate. An Artifact never overwrites the Track's original audio.

## Artifact set

The group of Artifacts one Job produces, sharing provenance and one presentation gain: a Source's canonical audio and preview, a Separation's Stems, Instrumental, and previews, or a Render set's outputs and previews.

## Batch export

An Export of every output in one Artifact set to one chosen folder, in a single action.

_Avoid_: Bulk export, mass export, export stems (the set also contains the Instrumental)

## Bundle

The complete, per-platform application package a user downloads: the frozen application, its Vendor binaries, and its licence files. A Bundle is replaced as a whole; nothing inside it is patched in place.

## Cache

The rebuildable on-disk store of imported Sources and derived Artifacts. It is shared across Workspaces and survives restarts, but is not a project library: its contents may be discarded and rebuilt from the Source.

## Corresponding Source

The source code, build scripts, and materials needed to rebuild a distributed binary, as defined by the GPL. Warblekit ships it with each release rather than relying on a repository link alone.

## Degraded mode

A way of running Warblekit with one capability missing — currently, Preview — while the rest of the app still works. A degraded mode is announced, never silent.

## Diagnostics report

The local summary of versions, paths, settings, and recent log lines a user copies when asking for help. Warblekit never uploads it, zips it, or writes it on its own.

## Export

Copying an Artifact, or a copy derived at export time from an Artifact or an Artifact set, out of Warblekit to a location on disk the user chooses. An Export always writes a new file and never overwrites an existing one; exporting an Artifact set writes each of its outputs into one chosen folder. Saving a local Source's Native file is a separate operation, not an Export.

## Export filename template

The one persisted preference that names Export files. It renders a base name from the Track and the exported Output's name, Output version, Pitch shift, Speed, and Section; the chosen Export format supplies the extension. It applies to every Export and never to Save original.

_Avoid_: naming convention, filename preset, naming pattern, filename scheme.

## Import

Loading a Track's audio from a Source into the Workspace and Cache. A local import reads a file; a YouTube import downloads it first.

_Avoid_: Load, add, ingest

## Instrumental

The non-vocal mix of a Track, stored as a derived Artifact (the sum of the Separation model's non-vocal Stems) and presented as one of the two primary Separation outputs. It is not a Stem.

## Interface language

The language Warblekit uses for user-visible text: window copy, page and component copy, error headlines and actions, Job stage and detail labels, consent notices, About summaries, and preflight/fatal dialog chrome. It is a user preference with a system-derived default, not a property of a Track or Source. The shipped selector offers System, English, and Română; System resolves the OS locale at each launch, and English is the source locale and fallback. Logs, the diagnostics report body, preflight report messages, CLI output, exported filenames and audio tags, native file-dialog filter descriptions, and licence documents remain English.

_Avoid_: UI language, language pack.

## Job

A long-running local operation with observable progress and cancellation: import, download, decode, Render, Separation, or Export.

## Keyboard shortcut

A key press that invokes a control's action without focusing or clicking that control. A Keyboard shortcut repeats an action the control already offers, creates no state of its own, and yields any key a focused field, slider, Section handle, or open dialog already owns.

_Avoid_: hotkey, keybinding, key binding, accelerator.

## Loop

A playback mode that repeats a Section instead of continuing past its out point. Loop is not part of a Section and does not affect Section export.

_Avoid_: repeat mode, A-B repeat, cycle.

## Mixdown

An Export of the stereo sum of one Output version's Stems under one frozen Mixer state, with the Artifact set's Presentation gain and the Section when one is committed, written as one file. It exists only for a version that carries Stems. A Mixdown is a derived copy, not an Artifact: it is never cached and never listed in an Artifact manifest, and its inputs are Stems only — the Original and Instrumental are never Mixdown inputs.

_Avoid_: mix, bounce, custom mix, render mix

## Mixer

The per-Stem mute, solo, and Mixer gain controls over the Stems of the active Output version. A Mixer shapes Preview and a Mixdown; it never rewrites an Artifact or the Artifact set's presentation gain.

_Avoid_: fader, volume, mix.

## Mixer gain

A per-Stem gain in decibels that the Mixer applies on top of the Artifact set's presentation gain. It is never written into an Artifact.

_Avoid_: volume, level, fader.

## Model weights

The pretrained parameters of a Separation model, downloaded separately for each model. A model's weights are installed when they are present locally and a Separation can use them; they are absent otherwise. Installing or removing them changes neither the model's place in the catalogue nor any cached Separation: existing Stems stay. They are a third-party download, not part of Warblekit's licensed bundle, and are not covered by its GPL-3.0 licence.

## Native file

The untouched file an Import copies into the Cache before decoding to canonical audio. For a local Import it is the user's own file; for a YouTube Import it is the downloaded media.

_Avoid_: Raw file, source file; "original" alone, which names the Outputs card's canonical master.

## Original

The unshifted master Artifact of a Track, presented first in Outputs. It is the canonical audio at 0 semitones and 100% Speed, not the Native file.

_Avoid_: Source file, raw file.

## Output

One playable row in the Outputs card: the Original or a shifted master, a Stem, or the Instrumental. Outputs are grouped under one Output version; the Instrumental is an Output but not a Stem.

_Avoid_: track, channel.

## Output version

The selection shown by the Outputs card's version tabs: Original — the Track's canonical master plus the current Separation's outputs — or one Render set. It is a presentation grouping, not an Artifact set: the Original selection spans a Source's canonical audio and a Separation's outputs. Selecting one never changes the Cache.

_Avoid_: Output tab, output group; Artifact set when the selection is meant.

## Partial

A file that is still being written and has not been promoted to an Artifact. Partials are never played, exported, or counted as cached audio, and they do not survive a restart.

## Peak normalize

The optional Export-time gain that scales an Export's selection so its loudest sample reaches −1 dBFS. A batch scales its whole Artifact set with one gain, preserving the balance between its files; a single Export and a Mixdown scale their one file. It applies only to the derived copy: never to an Artifact, a Preview, or the Cache.

_Avoid_: loudness normalization, normalization pass, limiting, maximizer.

## Pitch shift

A transformed version of a Track or Stem shifted by an integer number of semitones while preserving Speed.

## Playhead

The marker on a Waveform that shows the current playback position.

_Avoid_: cursor, marker, needle, progress thumb.

## Portable build

The Windows Bundle distributed as an archive with no installer. "Portable" describes the absence of installation, not where Warblekit keeps its data.

## Presentation gain

The one static attenuation an Artifact set records when its loudest sample exceeds full scale. It is applied when Previews and Exports are encoded and never written into master Artifacts.

_Avoid_: normalization, safety gain, set gain.

## Preflight

The startup checks that decide whether Warblekit can open, and with which capabilities. A failed preflight either stops the app before its window exists or puts it into a degraded mode.

## Preview

In-app playback of a Track or Artifact before Export.

## Recent files

The persisted MRU list of Sources, shown in the rail and reopened by re-importing from the Source's origin. Recent files keeps Sources and their origins; Restore keeps the Tracks most recently open and reads the cache.

_Avoid_: recent tracks, recent projects.

## Render

The explicit action that produces one Render set from a Track's original audio or from all of its Stems, for one pitch and Speed pair. A Render never modifies its inputs, does not imply a Separation, and leaves earlier sets cached as independent Artifacts.

## Render set

The Artifact set one Render produces for one pitch and Speed pair: the master, or every Stem plus the Instrumental, each transformed by that pair, with one shared presentation gain. The Outputs card shows it as one Output version.

## Renderer guard

A launch-time environment override that keeps the native window's web view on a renderer path known to paint correctly on a given host. It protects against a blank view; it is not a performance setting and does not change the page.

_Avoid_: workaround, fix

## Restore

The one-time offer, made when the Workspace is empty at launch, to reopen the Tracks most recently open from their committed cache manifests and with each Track's selected Output version. Restore is not a library: it keeps no names, folders, tags, search, or Mixer state, and clearing it never deletes cached audio.

_Avoid_: session, project, library; Recent files (when Restore is meant).

## Save original

Copying a local Source's Native file to a location the user chooses, byte for byte and with the Native file's extension. It never encodes, rewrites tags, applies gain, resamples, or downmixes, and it is not an Export because the Native file is not an Artifact.

_Avoid_: Passthrough export, native export, raw export.

## Section

A start and end point within one Output version's timeline. A Section is shared by every output in that version: when set, Play plays from In to Out once, Loop repeats it, and Section export writes it. It selects time only; it never changes audio, is not stored with the Track, and clears when the Output version changes.

_Avoid_: trim, selection, region, clip, range, marker.

## Section export

An Export of the audio inside a Section, either from one output or from every output that version exports in a batch. It applies the Artifact set's presentation gain and ignores the Mixer; it is never cached and never overwrites.

_Avoid_: trimmed export, clip export, range export, region export.

## Selected Stem

The one Mixer row that the Mute and Solo Keyboard shortcuts act on for a Track. It is a session-only selection, defaults to the first Stem, and changes with the Mixer row the user works in; it is not keyboard focus.

_Avoid_: focused Stem, active Stem.

## Separation

The local process that splits a Track into Stems using a Separation model.

## Separation model

The pretrained model a Separation runs, chosen for that Separation and recorded with it. It determines which Stems the Separation produces: Standard (`htdemucs`) and Fine-tuned (`htdemucs_ft`) yield four, Six stems (`htdemucs_6s`) yields six. It is not the Model weights themselves.

_Avoid_: engine, algorithm, separator.

## Source

Where a Track came from: a local audio file or a YouTube URL.

## Source offer

The shipped statement that identifies where Corresponding Source can be obtained and how to request it. It accompanies every binary artifact, not just the repository.

## Speed

How fast an Artifact plays relative to its input, as a percentage, with pitch and formants unchanged. 100% is the Original's Speed. A Render fixes one Speed for its whole Render set.

_Avoid_: tempo, rate, time-stretch, playback speed.

## Stem

An isolated component of a Track produced by Separation. Which Stems a Separation produces depends on its Separation model: four (vocals, drums, bass, other) for Standard and Fine-tuned, or six (adding guitar and piano) for Six stems. Vocals and the Instrumental are presented as the primary outputs.

## Thin AppImage

The single-file Linux Bundle that relies on the host's GTK, WebKitGTK, and GStreamer for its native window and Preview instead of carrying them. It is not self-contained, and it is not the primary Linux artifact.

## Third-party notices

The shipped inventory of every third-party component, its version, licence, and source link.

## Track

A single audio item loaded into the Workspace, identified by its Source and title, with one original audio artifact.

## Vendor binary

A third-party executable shipped inside a Bundle rather than installed by the user — currently FFmpeg, ffprobe, Rubber Band, and Deno. Each keeps its own licence and notice.

## Waveform

The peak envelope strip in the transport that shows the shape of the selected Artifact's audio and carries the Playhead and the Section's in and out handles. It is a seek aid and a Section handle surface, never an audio editor: no gesture changes the audio. It is not a spectrum or a visualizer.

_Avoid_: spectrum, spectrogram, visualizer, waveform editor, scrubber, progress bar.

## Workspace

The collection of Tracks and their Artifacts for the current run of Warblekit. It starts empty on every launch; a Restore may re-add the Tracks most recently open, but the Workspace keeps no names, folders, tags, search, or Mixer state of its own and is not a persistent project library.

## YouTube import

Loading a Track's audio from a YouTube URL. It is the only operation in Warblekit that uses the network, and Warblekit accepts a single public, non-age-gated video per import — no playlists, channels, accounts, or cookies.
