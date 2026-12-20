# Export filename template: default parity, validation, and the Batch name list

This is the in-tree verification record for the Export filename template specified in
[#139](https://github.com/alexmarincu/stemforge/issues/139), decided in
[ADR-0029](../adr/0029-export-filenames-come-from-one-token-template.md), and described in
[Settings, format, and YouTube rows](../design/04.13-settings-format-and-youtube-rows.md)
and the Export sheet in [Toasts and dialogs](../design/04.12-toasts-and-dialogs.md). The copy
contract is in
[`docs/i18n/ro/terms.md`](../i18n/ro/terms.md). It answers seven questions about the
shipped code:

1. Does the shipped default reproduce every name the code produced before the template?
2. Does Save original stay outside the template?
3. Do the three scenarios in #139 hold: `{track} - {output}` for a Batch export,
   `{track} [{version}]` for multiple Renders, and `name (2).ext` for a repeated Export?
4. Do a custom template, invalid syntax, Reset, and persistence across a restart behave?
5. Does the Settings live preview use the selected Track, the fixed example, and the
   selected Track's committed Section boundaries?
6. Do long and Unicode titles, the 120-character and 255-byte caps, and the Romanian
   catalogue hold?
7. Does the Batch per-file name list follow the template, format, Section, and Output
   version, freeze queued work and Retry, and keep two templates from deduping?

The UI matrix was executed through the repository's headless NiceGUI simulation
(`nicegui.testing.user_simulation`, the `tests/ui` harness). No physical display and no
native WebKitGTK window were used in this record. The scenario probe is a local script
outside the repository; it imports the shipped service and the test helpers that commit
real artifacts through the production `ArtifactStore`.

## Host

| Item | Value |
| --- | --- |
| System | Archcraft rolling, Linux `7.3.6-arch1-2`, x86_64 |
| CPU | Intel Core i7-4800MQ, 4 cores, 8 threads, 23 GiB RAM |
| Python | 3.14.6 in the `uv` project venv (system Python 3.14.10) |
| FFmpeg and ffprobe | system `n9.1` from `PATH`; the pinned vendor set was not present |
| NiceGUI | 4.0.0 |
| pytest | 9.2.0 |
| App code | integration tip `9384476` plus this verification record |
| App home | per-test temporary homes; no user home or cache was read or written |

## Procedure

### Full gate

The full local gate was run from this worktree:

```sh
scripts/check.sh
```

It runs the lock check, the frozen sync, formatting, linting, typing, import contracts,
the optional shell and PowerShell checks, the licence tree, the licensing, unit, and UI
markers, the self-test, the vendor check when present, and the integration marker. The
results are in the Gate section.

### Headless UI simulation

The Settings dialog, Export sheet, and Mixdown sheet were exercised through the
repository's NiceGUI `user_simulation` harness. It builds the real page and dialog
element tree in-process, types into the real fields, clicks the real controls, polls the
page, and reads the rendered text and markers. It is not a physical display, a browser,
or a native WebKitGTK window, so it does not show visual layout, focus painting, or a
real OS save dialog; those are outside this record.

```sh
uv run --no-sync pytest tests/ui/test_settings_dialog.py -q
uv run --no-sync pytest tests/ui/test_export_flow.py tests/ui/test_mixdown_flow.py -q \
  -k "template or batch or collision or suffix"
```

The first command passed 26 tests. The second passed 21 tests with 61 deselected. The
full gate then repeated the entire UI marker: 398 selected.

### Unit and integration evidence

```sh
uv run --no-sync pytest tests/unit/test_export_template.py tests/unit/test_export_names.py \
  tests/unit/test_settings.py tests/unit/test_copy_policy.py tests/unit/test_romanian_catalog.py -q
uv run --no-sync pytest tests/unit/test_export_service.py tests/unit/test_export_batch.py -q
uv run --no-sync pytest -m integration tests/integration/test_export_job.py -q \
  -k "template or repeated or collision or long_title or save_original"
uv run --no-sync pytest -m integration tests/integration/test_mixdown_job.py -q \
  -k "template or retry or mixdown"
```

The first command passed 289 tests, the second 103, the export integration selection 10
with 31 deselected, and the Mixdown integration selection 20.

### Scenario probe

The two #139 template scenarios are rendered through the shipped service against real
committed Source, Separation, and Render artifacts:

```sh
uv run --no-sync python /tmp/opencode/t206/probe_scenarios.py
```

The probe built a Source, a four-Stem Separation, and four Render sets (Original, +3
semitones, 90 percent Speed, and the pair), then asked the service for the Batch targets
and the Render targets. Its output is quoted in the scenario table below. It is a
service-level enumeration, not a Job write; the integration tests write the same names
through the real Job path.

### Copy pass

The English and Romanian catalogues are the only source of user-visible copy. The UI
sources carry catalogue keys, not prose. The glossary's avoided synonyms were searched
for directly:

```sh
grep -rniE 'naming convention|filename preset|naming pattern|filename scheme' \
  src/stemforge/i18n/catalogs src/stemforge/ui
grep -rniE 'convenție de denumire|presetare nume fișier|model de denumire|schemă nume fișier' \
  src/stemforge/i18n/catalogs src/stemforge/ui
```

Both commands exited 1 with no output. `tests/unit/test_copy_policy.py` scans both
catalogues for the English and Romanian avoided forms; it passed 31 tests. The terms
table check in the same file passed, so every avoided form is documented in
`docs/i18n/ro/terms.md`.

## Results

### 1. Default parity

`tests/unit/test_export_names.py::test_the_default_template_reproduces_every_shipped_name`
is a table over the shipped names. Its cases cover the following targets, and every
expected value passed unchanged:

| Target | Context | Rendered base name |
| --- | --- | --- |
| Original (unshifted master) | no role, no shift | `Song` |
| Original role | `role=original` | `Song` |
| Stem | `role=vocals` | `Song - Vocals` |
| Instrumental | `role=instrumental` | `Song - Instrumental` |
| Shifted master | `semitones=+3` | `Song +3st` |
| Slowed Render | `speed_percent=90` | `Song 90pct` |
| Shifted-and-slowed Render | `semitones=+3`, `speed_percent=90` | `Song +3st 90pct` |
| Section | `[0m45.250s-1m10.000s]` | `Song [0m45.250s-1m10.000s]` |
| Stem inside a Section | `role=vocals` plus the suffix | `Song - Vocals [0m45.250s-1m10.000s]` |
| Mixdown | `role=mixdown` | `Song - Mixdown` |
| Shifted-and-slowed Mixdown in a Section | all three | `Song - Mixdown +3st 90pct [0m45.250s-1m10.000s]` |

The Batch path is pinned separately: `tests/unit/test_export_service.py::
test_the_default_template_keeps_every_batch_name_unchanged` asserts
`Song - Vocals.wav`, `Song - Instrumental.wav`, `Song - Drums.wav`, `Song - Bass.wav`, and
`Song - Other.wav` for the live Separation, and the same five names with
`+3st 90pct` for the slowed and shifted Render. The Mixdown Job's default names are
asserted by `tests/integration/test_mixdown_job.py::test_a_neutral_mixdown_matches_the_original_master`
and the Section and Render Mixdown tests.

Save original is outside the template: `tests/unit/test_export_service.py::
test_a_stored_template_never_names_the_imported_file` and
`tests/ui/test_export_flow.py::test_save_original_ignores_a_custom_export_filename_template`
both passed. With the custom template `{output} - {track} ({version})`, the Export sheet
shows the templated name for the Export, while Save original opens with the Native file's
own `Song.flac`.

### 2. The three #139 scenarios

| Scenario | Evidence | Result |
| --- | --- | --- |
| `{track} - {output}` for a Batch export | The scenario probe asked `export_batch_targets` for a four-Stem Separation with the exact template. The output was `['Song - Vocals.wav', 'Song - Instrumental.wav', 'Song - Drums.wav', 'Song - Bass.wav', 'Song - Other.wav']`. The same path is exercised with the mirrored `{output} - {track}` order by `tests/ui/test_export_flow.py::test_a_stored_template_drives_every_batch_file_name` and `tests/integration/test_export_job.py::test_a_custom_template_names_every_file_in_a_batch`. | Passed. Every Batch file carries the Track and its Output. |
| `{track} [{version}]` for multiple Renders | The scenario probe built Original, +3 semitones, 90 percent, and +3/90 Render sets and asked `export_targets` with the exact template. The output was `['Song Original.wav', 'Song +3st.wav', 'Song 90pct.wav', 'Song +3st 90pct.wav']`. The square brackets are the optional-group syntax, so they do not appear in the name; `[[` and `]]` are the escapes for literal brackets. For comparison, `{track} [[{version}]]` renders `Song [Original].wav`, `Song [+3st].wav`, `Song [90pct].wav`, and `Song [+3st 90pct].wav`. `tests/unit/test_export_template.py::test_a_group_renders_only_when_every_token_inside_is_non_empty` and `test_every_token_combination_renders_only_the_present_groups` pin the group rule. | Passed. Each Render set is distinguishable by its version. |
| A repeated export lands as `name (2).ext` | `tests/integration/test_export_job.py::test_repeated_exports_never_overwrite_and_walk_the_collision_suffixes` writes `Song.wav`, `Song (2).wav`, and `Song (3).wav` and checks the first file's bytes are unchanged. `test_a_repeated_section_export_never_overwrites_and_walks_the_collisions` does the same for a Section. `tests/integration/test_export_job.py::test_a_custom_template_keeps_the_collision_sequence` does it for `{output} - {track}`. `tests/integration/test_mixdown_job.py::test_a_mixdown_retry_keeps_the_submitted_template` writes `Original - Song - Mixdown.wav` then `Original - Song - Mixdown (2).wav`. | Passed. Nothing is overwritten. |

### 3. Custom template, invalid template, Reset, and persistence

| Check | Evidence | Result |
| --- | --- | --- |
| Custom template persists and validates | `tests/unit/test_export_service.py::test_the_export_filename_template_reads_writes_and_validates`; `tests/ui/test_settings_dialog.py::test_typing_a_valid_template_persists_it_and_updates_the_preview` | Passed. A valid edit writes to `SettingsStore` and the field keeps it. |
| Invalid template keeps the last valid value | `tests/ui/test_settings_dialog.py::test_an_invalid_template_shows_the_error_and_keeps_the_last_valid_value`; `tests/unit/test_export_template.py::test_invalid_templates_raise_the_typed_validation_error` | Passed. `{artist}` shows the inline error, the stored value and preview keep the last valid template, and reopening the dialog shows the valid value. |
| Empty, unknown token, unmatched brace, unmatched bracket | `tests/unit/test_export_template.py::test_the_error_reason_is_a_domain_enum_member` and its table | Passed. All four reasons are stable domain values. |
| Reset | `tests/ui/test_settings_dialog.py::test_reset_restores_and_persists_the_shipped_default` | Passed. Reset restores `{track}[ - {output}][ {pitch}][ {speed}][ {section}]`, persists it, and survives closing and reopening Settings. |
| Restart persistence | `tests/unit/test_settings.py::test_export_filename_template_round_trips_and_keeps_the_schema_version` | Passed. A second `SettingsStore` reads the custom value; `schema_version` stays 1; the field is written to `settings.json`. |
| Bad persisted value | `tests/unit/test_settings.py::test_a_bad_persisted_export_filename_template_falls_back_to_the_default` | Passed for `{artist}`, empty, `42`, `None`, and a list. The default returns with a log warning, Recent files survive, and no `settings.corrupt-*.json` is created. |
| No-op write | `tests/unit/test_settings.py::test_set_export_filename_template_is_a_no_op_for_the_same_value` | Passed. The same value does not rewrite the file. |
| Native dialog remains editable | `tests/ui/test_export_flow.py::test_a_stored_template_drives_the_single_file_name_and_save_seed`; `test_a_stored_template_drives_the_section_name_seed_and_typed_name_wins`; `tests/ui/test_mixdown_flow.py::test_a_stored_template_drives_the_mixdown_name_seed_and_typed_name_wins` | Passed. The template seeds the save request, and a typed name still wins for single, Section, and Mixdown Exports. |

### 4. Settings live preview

| Check | Evidence | Result |
| --- | --- | --- |
| Export section and fixed example | `tests/ui/test_settings_dialog.py::test_the_export_section_renders_between_behaviour_and_support` | Passed. The section sits between Behaviour and Support; the default field, six tokens, Reset, fineprint, and the five example rows are present: `Example Track`, `Example Track - Vocals`, `Example Track - Vocals +3st 90pct`, `Example Track - Mixdown`, and `Example Track [0m45.250s-1m10.000s]`. |
| Selected Track | `tests/ui/test_settings_dialog.py::test_the_preview_uses_the_selected_track_title` | Passed. Selecting `Local Song.wav` changes the Original row to `Local Song` and the Stem row to `Local Song - Vocals`. |
| Selected Track's committed Section | `tests/ui/test_settings_dialog.py::test_the_preview_section_uses_the_selected_tracks_committed_boundaries` | Passed. With `Section(0, 44_100)` committed, the Section row reads `Local Song [0m00.000s-0m01.000s]`, and the same boundaries survive a custom `{track}[ {section}]` edit. |
| Service preview seam | `tests/unit/test_export_service.py::test_the_export_filename_preview_uses_the_template_for_every_example_row` and `test_the_export_filename_preview_uses_the_supplied_section_boundaries` | Passed. The service renders all five rows from the same template and uses the supplied Section. |
| Unicode and long titles | `tests/ui/test_settings_dialog.py::test_the_preview_preserves_a_unicode_track_title`; `test_the_preview_shortens_a_long_track_title_to_the_base_cap` | Passed. `Björk` stays `Björk`; a 200-character title becomes 120 characters and the Stem row still ends ` - Vocals`. |
| Romanian catalogue | `tests/ui/test_settings_dialog.py::test_the_export_copy_renders_in_romanian`; `tests/unit/test_romanian_catalog.py` (21 tests) | Passed. The label reads `Șablon nume fișier export`, Reset reads `Resetează la valoarea implicită`, the example row reads `Piesă exemplu - Vocals`, and an unknown token reads `Token necunoscut: {artist}.` The catalogue suite passes its key, placeholder, plural, and diacritic checks. |

### 5. Long titles, Unicode, and the caps

| Check | Evidence | Result |
| --- | --- | --- |
| 120-character base cap | `tests/unit/test_export_names.py::test_the_suggested_base_name_is_capped`; `test_a_long_title_is_cut_around_a_custom_suffix_not_through_it`; `test_a_template_without_track_falls_back_to_the_sanitizer_cap` | Passed. The base is at most 120 characters; a custom suffix is not cut through. |
| 255-byte filename cap | `tests/unit/test_export_names.py::test_a_multibyte_name_never_exceeds_the_byte_cap`; `test_a_collision_suffix_stays_within_the_byte_cap`; `test_a_multibyte_custom_section_name_keeps_its_tail_inside_the_byte_cap`; `tests/integration/test_export_job.py::test_a_long_title_is_capped_and_never_exceeds_255_bytes` | Passed. The encoded name stays at or below 255 bytes, including the suffix and the Section tail. |
| Trailing Section protection | `tests/unit/test_export_names.py::test_a_long_title_keeps_the_section_suffix_and_the_base_cap`; `tests/unit/test_export_service.py::test_a_long_section_target_keeps_the_default_section_tail_inside_every_cap` | Passed. A trailing `{section}` survives title truncation inside the character and byte caps. |
| Unicode preserved | `tests/ui/test_settings_dialog.py::test_the_preview_preserves_a_unicode_track_title`; the scenario probe printed `unicode: Björk.flac`; `tests/unit/test_export_names.py` uses an emoji title under the byte cap | Passed. No transliteration; the illegal-character sanitizer leaves Unicode letters alone. |
| Windows-safe names | `tests/unit/test_export_names.py::test_illegal_windows_characters_are_replaced`; `test_reserved_device_names_are_prefixed`; `test_trailing_dots_and_spaces_are_removed`; `tests/integration/test_export_job.py::test_a_reserved_device_name_is_prefixed`; `test_illegal_characters_and_trailing_dots_are_repaired` | Passed. Reserved devices are prefixed, illegal characters and control characters become `_`, and trailing dots and spaces are trimmed. |

### 6. Batch name list, freeze, and deduplication

| Check | Evidence | Result |
| --- | --- | --- |
| Template updates the list | `tests/ui/test_export_flow.py::test_the_batch_sheet_reads_the_current_template_for_every_name` | Passed. With `{output} - {track}` the list shows `Vocals - Song.wav` and the four other roles; changing the template to `{track} ({output})` and the format to FLAC re-renders `Song (Vocals).flac` and the rest. |
| Format updates the list | `tests/ui/test_export_flow.py::test_the_batch_sheet_lists_every_default_name_and_follows_the_format` | Passed. Switching WAV 24 to FLAC 24 changes every suffix without renaming the base. |
| Section updates the list | `tests/ui/test_export_flow.py::test_all_outputs_in_this_version_exports_one_suffixed_batch` | Passed. The list carries `[0m10.000s-0m20.000s]` on every name. |
| Output version updates the list | `tests/ui/test_export_flow.py::test_the_batch_sheet_lists_the_active_version_names` | Passed. The live Separation lists unshifted names; switching to the +3/90 Render lists `Song - Vocals +3st 90pct.wav` and the rest. |
| A custom template reaches the files | `tests/ui/test_export_flow.py::test_a_stored_template_drives_every_batch_file_name`; `tests/integration/test_export_job.py::test_a_custom_template_names_every_file_in_a_batch` | Passed. The written files match the listed names. |
| Queued Batch keeps its template | `tests/unit/test_export_service.py::test_a_queued_batch_keeps_the_template_frozen_at_submission` | Passed. Changing Settings after submission does not rename the queued work. |
| Batch Retry keeps the template and destination | `tests/ui/test_export_flow.py::test_a_partial_batch_retry_keeps_the_template_and_destination_frozen` | Passed. After a failed item, a new template and export directory are ignored; Retry writes `Drums - Song.wav` in the original destination. |
| Section Retry keeps the template | `tests/ui/test_export_flow.py::test_a_failed_section_export_keeps_the_frozen_template_for_every_retry_path` | Passed. Reopening the sheet and Retry both use the frozen template and the typed destination. |
| Two templates never dedupe | `tests/unit/test_export_service.py::test_two_templates_produce_different_export_identities`; `test_two_templates_produce_different_batch_identities` | Passed. The template is part of Job identity, so two templates submit two Jobs. |
| Template is in Job identity | `tests/unit/test_export_service.py::test_submit_export_uses_the_stored_template_in_the_identity_and_preview`; `test_submit_export_batch_uses_the_stored_template_in_the_identity`; `tests/integration/test_mixdown_job.py::test_a_mixdown_retry_keeps_the_submitted_template` | Passed. The identity carries `template:<string>` and the preview carries the rendered name. |

## Domain docs

| Document | Check | Result |
| --- | --- | --- |
| [ADR-0029](../adr/0029-export-filenames-come-from-one-token-template.md) | Token set, empty-token rules, default string, optional groups and escapes, no `{ext}`, additive settings field, preview, freeze, Save original, caps, and the ADR 0016 dependency. | Matches the shipped behaviour. The Consequences sentence names ADRs 0016, 0017, 0018, 0025, and 0029. |
| [`GLOSSARY.md`](../../GLOSSARY.md) | **Export filename template** definition and its `_Avoid:_` line. | Matches. The term applies to every Export and never to Save original; the avoided synonyms are naming convention, filename preset, naming pattern, and filename scheme. |
| [6.7 Export](../architecture/06.07-export.md) | The `domain/export_template.py` seam, the application edit/preview collaborator, the settings field, and the Export job's template input. | Matches. |
| [Settings, format, and YouTube rows](../design/04.13-settings-format-and-youtube-rows.md) and [Toasts and dialogs](../design/04.12-toasts-and-dialogs.md) | The Settings Export section, the five preview rows, the invalid-field state, and the Batch Files row. | Matches. |
| [`docs/i18n/ro/terms.md`](../i18n/ro/terms.md) | **Șablon nume fișier export** and the avoided Romanian renderings. | Matches. |

No inconsistency was found, so no domain document was changed by this ticket.

## Gate

The full gate was run from this worktree. The final run below exited 0:

| Step | Result |
| --- | --- |
| `uv lock --check` | Resolved 109 packages; passed. |
| `uv sync --frozen --inexact` | Passed; 97 packages checked (installed on the first run). |
| `uv run ruff format --check .` | 343 files already formatted. |
| `uv run ruff check .` | All checks passed. |
| `uv run mypy src/stemforge` | Success: no issues found in 106 source files. |
| `uv run lint-imports` | 4 contracts kept, 0 broken. |
| `shellcheck -x …` | **Not run**: `shellcheck` is not installed; `check.sh` skipped it. |
| `pwsh` syntax check | **Not run**: `pwsh` is not usable; `check.sh` skipped it. |
| `generate_notices.py --check-release` | `release.toml: ok`. |
| `generate_notices.py --check` | 205 files match. |
| `pytest -m licensing` | 28 passed. |
| `pytest -m unit` | 1965 passed, 3 skipped. |
| `pytest -m ui` | 398 passed. |
| `stemforge --self-test` | 17 ok, 2 skipped, 0 failed; exit 0. |
| vendor verify | Skipped because `vendor/ffmpeg` and `vendor/deno` are not present; development tools resolve from `PATH`. |
| `pytest -m integration` | 228 passed, 12 skipped. |

An earlier full run hit one unrelated flake in
`tests/ui/test_mixdown_flow.py::test_a_non_positive_peak_has_no_clipping_warning_and_still_exports[None]`:
the harness did not see `mixer-export` within its three retries. The isolated rerun
passed in 1.18 s, and the final full run above passed the whole UI marker.

## Decision

The shipped Export filename template passes the checks in this record on this host. The
default reproduces every name the code produced before the template, Save original still
writes the Native file's own name, and the three #139 scenarios hold: a
`{track} - {output}` Batch export names every Output, `{track} [{version}]` distinguishes
the Render sets, and a repeated export walks ` (2)`, ` (3)`. A custom template persists
and seeds every Export mode while the native dialog stays editable; invalid syntax keeps
the last valid template; Reset restores the shipped default; a hand-edited bad value falls
back without corrupt-settings recovery. The Settings preview follows the selected Track,
the fixed example, and the selected Track's committed Section boundaries. Long and
Unicode titles keep the 120-character base and 255-byte filename caps and the trailing
Section tail, and the Romanian catalogue renders the new copy. The Batch list follows the
template, format, Section, and Output version, queued work and Retry keep their frozen
template, and two templates never dedupe. The full gate passes.

## Limits

- The UI matrix used the headless NiceGUI simulation, not a physical display, browser, or
  native WebKitGTK window. It does not prove visual layout, focus painting, or the real OS
  save dialog; those are outside this record.
- The scenario probe is a service-level enumeration through the shipped service and real
  committed artifacts. It does not run a Batch or Render Job itself; the integration tests
  write the same names through the Job path.
- The two #139 scenarios were checked with the exact template strings from the issue. The
  `[...]` in `{track} [{version}]` is the optional-group syntax, so it does not render
  literal brackets; the literal form needs `[[` and `]]`. This record states the rendered
  names rather than assuming the brackets appear.
- One Linux host. Windows path behaviour is covered by the unit sanitizer and integration
  tests, not by a Windows host.
- The 120-character and 255-byte caps are asserted in unit and integration tests; no
  Windows filesystem was written to.
- The Romanian check is a catalogue and headless-render check, not a native window run.
- The first full-gate run hit the unrelated headless Mixdown timing flake described under
  Gate. The isolated rerun and the final full gate passed, but the flake is not explained
  by this record.
