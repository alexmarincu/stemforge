"""The Export service seams: target enumeration, submission, and result reads."""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock

import pytest

from stemforge import errors
from stemforge.application import (
    ExportBatchItem,
    ExportBatchItemState,
    ExportBatchResult,
    ExportedFile,
    ImportedFile,
    MixdownChannel,
    MixdownSnapshot,
    MixerChannelState,
    MixerState,
    SavedOriginal,
    ServiceEngines,
    WorkspaceService,
)
from stemforge.artifacts import ArtifactStore
from stemforge.domain.cancellation import CancelToken
from stemforge.domain.display import LabelRef
from stemforge.domain.export_template import (
    DEFAULT_EXPORT_FILENAME_TEMPLATE,
    ExportFilenameTemplateError,
)
from stemforge.domain.models import (
    JobKind,
    JobState,
    OriginKind,
    Source,
    SourceMetadata,
    Track,
)
from stemforge.domain.section import Section, section_length_samples
from stemforge.domain.workspace import Workspace
from stemforge.engines.media import CanonicalMetadata, ExportFormat, MediaInfo, MediaTool
from stemforge.errors import StemForgeError
from stemforge.jobs.job import Job, JobContext
from stemforge.jobs.models import JobSnapshot
from stemforge.pipeline.export_job import ExportTarget as ExportJobTarget
from stemforge.pipeline.export_job import (
    english_target_label,
    resolve_export_target,
    run_export_job,
)
from stemforge.pipeline.export_names import (
    MAX_BASE_CHARS,
    MAX_FILENAME_BYTES,
    section_suffix,
)
from stemforge.platform.paths import AppPaths
from stemforge.settings import SettingsStore

pytestmark = pytest.mark.unit

LOG = logging.getLogger("test.export-service")

SOURCE_ID = "src-export"
TITLE = "Song"


def _entry(path: Path, role: str) -> dict[str, object]:
    data = path.read_bytes()
    return {
        "path": path.name,
        "role": role,
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }


def _commit_source(
    store: ArtifactStore,
    *,
    title: str = TITLE,
    gain_db: float = 0.0,
    native: bytes | None = None,
    origin_kind: OriginKind = OriginKind.FILE,
) -> str:
    staging = store.stage("source-job")
    canonical = staging / "canonical.wav"
    canonical.write_bytes(b"fake canonical audio")
    files = [_entry(canonical, "canonical")]
    if native is not None:
        native_path = staging / "native.flac"
        native_path.write_bytes(native)
        files.insert(0, _entry(native_path, "native"))
    store.commit_source(
        staging,
        SOURCE_ID,
        {
            "schema_version": 1,
            "kind": "source",
            "source_id": SOURCE_ID,
            "created_at": datetime(2026, 11, 16, 9, 0, tzinfo=UTC).isoformat(),
            "origin": "https://www.youtube.com/watch?v=abc"
            if origin_kind is OriginKind.YOUTUBE
            else "/music/song.wav",
            "origin_kind": origin_kind.value,
            "gain_db": gain_db,
            "metadata": {
                "title": title,
                "artist": "Artist",
                "album": "Album",
                "track": "1",
                "date": "2026",
                "comment": "Comment",
                "duration_s": 120.0,
                "sample_rate": 44_100,
                "channels": 2,
            },
            "files": files,
        },
    )
    return SOURCE_ID


def _commit_separation(
    store: ArtifactStore,
    *,
    gain_db: float = -2.0,
    stems: tuple[str, ...] = ("vocals", "drums", "bass", "other"),
) -> None:
    staging = store.stage("separation-job")
    files = []
    for role in (*stems, "instrumental"):
        path = staging / f"{role}.wav"
        path.write_bytes(f"fake {role}".encode())
        files.append(_entry(path, role))
    store.commit_separation(
        staging,
        SOURCE_ID,
        {
            "schema_version": 1,
            "kind": "separation",
            "source_id": SOURCE_ID,
            "created_at": datetime(2026, 11, 16, 9, 5, tzinfo=UTC).isoformat(),
            "gain_db": gain_db,
            "stems": list(stems),
            "files": files,
        },
    )


def _commit_render(
    store: ArtifactStore,
    key: str,
    *,
    scope: str,
    semitones: int,
    roles: tuple[str, ...],
    gain_db: float,
    minute: int,
    speed_percent: int = 100,
    duration_s: float | None = None,
    schema_version: int = 2,
) -> str:
    staging = store.stage(f"render-job-{key}")
    files = []
    for role in roles:
        path = staging / f"{role}.wav"
        path.write_bytes(f"fake render {role}".encode())
        files.append(_entry(path, role))
    manifest: dict[str, object] = {
        "schema_version": schema_version,
        "kind": "render",
        "source_id": SOURCE_ID,
        "render_key": key,
        "created_at": datetime(2026, 11, 16, 10, minute, tzinfo=UTC).isoformat(),
        "scope": scope,
        "semitones": semitones,
        "speed_percent": speed_percent,
        "gain_db": gain_db,
        "files": files,
    }
    if duration_s is not None:
        manifest["duration_s"] = duration_s
    store.commit_render(staging, key, manifest)
    return key


class RecordingRunner:
    """A submit/snapshot double; no Job ever executes in these tests."""

    def __init__(self) -> None:
        self.submitted: list[Job] = []
        self.snapshot_value: JobSnapshot | None = None
        self.next_id = "job-export"

    def submit(self, job: Job) -> str:
        self.submitted.append(job)
        return self.next_id

    def snapshot(self, job_id: str) -> JobSnapshot:
        if self.snapshot_value is None or self.snapshot_value.job_id != job_id:
            raise KeyError(job_id)
        return self.snapshot_value

    def jobs(self) -> list[JobSnapshot]:
        return [
            JobSnapshot(job_id=self.next_id, kind=job.kind, state=JobState.QUEUED)
            for job in self.submitted
        ]


def _service(
    tmp_path: Path,
    *,
    with_media: bool = True,
    media: object | None = None,
) -> tuple[WorkspaceService, ArtifactStore, RecordingRunner, Workspace]:
    paths = AppPaths.for_home(tmp_path / "home").ensure()
    store = ArtifactStore(paths)
    runner = RecordingRunner()
    workspace = Workspace()
    engine = media if media is not None else (object() if with_media else None)
    service = WorkspaceService(
        SettingsStore(paths),
        paths=paths,
        artifacts=store,
        runner=runner,  # type: ignore[arg-type]
        engines=ServiceEngines(media=engine),  # type: ignore[arg-type]
        workspace=workspace,
    )
    return service, store, runner, workspace


def _add_track(
    store: ArtifactStore,
    workspace: Workspace,
    *,
    title: str = TITLE,
) -> Track:
    artifact = store.find_source(SOURCE_ID)
    assert artifact is not None
    source = Source(
        source_id=SOURCE_ID,
        origin="/music/song.wav",
        origin_kind=OriginKind.FILE,
        metadata=SourceMetadata(title=title, artist="Artist", duration_s=120.0),
        canonical_path=artifact.canonical_path,
        created_at=artifact.created_at,
    )
    track = Track(track_id="track-export", source=source, title=title)
    workspace.add_track(track)
    return track


def test_export_targets_lists_only_the_master_for_a_plain_source(tmp_path: Path) -> None:
    service, store, _, workspace = _service(tmp_path)
    _commit_source(store, gain_db=-1.5)
    track = _add_track(store, workspace)

    targets = service.export_targets(track)

    assert [target.key for target in targets] == ["master"]
    master = targets[0]
    assert isinstance(master, ExportJobTarget)
    assert master.label.key == "common.original"
    assert dict(master.label.context) == {}
    assert master.base_name == TITLE
    assert master.gain_db == pytest.approx(-1.5)
    assert master.path == store.sources_dir / SOURCE_ID / "canonical.wav"


def test_a_section_names_the_export_after_its_boundaries(tmp_path: Path) -> None:
    service, store, _, workspace = _service(tmp_path)
    _commit_source(store)
    _commit_separation(store)
    track = _add_track(store, workspace)
    master = service.export_targets(track)[0]
    vocals = next(target for target in service.export_targets(track) if target.key == "stem:vocals")
    section = Section(1_995_525, 3_087_000)

    assert master.base_name_for(None) == master.base_name == TITLE
    assert master.base_name_for(section) == f"{TITLE} [0m45.250s-1m10.000s]"
    assert vocals.base_name_for(section) == (f"{TITLE} - Vocals [0m45.250s-1m10.000s]")


def test_a_custom_template_drives_target_names_and_the_final_file_name(tmp_path: Path) -> None:
    service, store, _, workspace = _service(tmp_path)
    _commit_source(store)
    _commit_separation(store)
    track = _add_track(store, workspace)
    vocals = next(target for target in service.export_targets(track) if target.key == "stem:vocals")
    section = Section(1_995_525, 3_087_000)

    assert vocals.base_name_for(None, template="{output} - {track}") == "Vocals - Song"
    assert (
        vocals.base_name_for(section, template="{track}[ {section}]")
        == f"{TITLE} [0m45.250s-1m10.000s]"
    )
    assert vocals.file_name(".flac", template="{output} - {track}") == "Vocals - Song.flac"
    assert (
        vocals.file_name(".wav", section=section, template="{track}[ {section}]")
        == f"{TITLE} [0m45.250s-1m10.000s].wav"
    )
    assert vocals.file_name(".wav", template="{track}/{output}") == "Song_Vocals.wav"
    assert vocals.file_name(".flac", template="{track}/{output}") == "Song_Vocals.flac"


def test_the_export_filename_template_reads_writes_and_validates(tmp_path: Path) -> None:
    service, _, _, _ = _service(tmp_path)
    custom = "{output} - {track}"

    assert service.export_filename_template() == DEFAULT_EXPORT_FILENAME_TEMPLATE
    service.set_export_filename_template(custom)

    assert service.export_filename_template() == custom
    with pytest.raises(ExportFilenameTemplateError) as raised:
        service.set_export_filename_template("{artist}")
    assert raised.value.reason == "unknown_token"
    assert service.export_filename_template() == custom

    validation = service.validate_export_filename_template("{artist}")
    assert validation.valid is False
    assert (validation.reason, validation.token) == ("unknown_token", "artist")
    assert service.validate_export_filename_template(custom).valid is True


def test_the_export_filename_preview_uses_the_template_for_every_example_row(
    tmp_path: Path,
) -> None:
    service, _, _, _ = _service(tmp_path)
    template = "{track}[ - {output}][ - {version}][ {section}]"

    preview = service.preview_export_filename_template(template, title="Song")

    assert [row.key for row in preview.rows] == [
        "original",
        "stem",
        "shifted_speed_stem",
        "mixdown",
        "section",
    ]
    assert {row.key: row.base_name for row in preview.rows} == {
        "original": "Song - Original",
        "stem": "Song - Vocals - Original",
        "shifted_speed_stem": "Song - Vocals - +3st 90pct",
        "mixdown": "Song - Mixdown - Original",
        "section": "Song - Original [0m45.250s-1m10.000s]",
    }


def test_the_export_filename_preview_uses_the_supplied_section_boundaries(
    tmp_path: Path,
) -> None:
    service, _, _, _ = _service(tmp_path)
    template = "{track}[ {section}]"

    preview = service.preview_export_filename_template(
        template,
        title="Song",
        section=Section(0, 44_100),
    )

    rows = {row.key: row.base_name for row in preview.rows}
    assert rows["section"] == "Song [0m00.000s-0m01.000s]"
    assert rows["original"] == "Song"


def test_export_targets_adds_unshifted_stems_and_the_instrumental(tmp_path: Path) -> None:
    service, store, _, workspace = _service(tmp_path)
    _commit_source(store)
    _commit_separation(store, gain_db=-2.0)
    track = _add_track(store, workspace)

    targets = service.export_targets(track)

    assert [target.key for target in targets] == [
        "master",
        "stem:vocals",
        "stem:drums",
        "stem:bass",
        "stem:other",
        "instrumental",
    ]
    stems = {target.key: target for target in targets}
    assert stems["stem:vocals"].label.key == "role.vocals"
    assert stems["stem:vocals"].base_name == f"{TITLE} - Vocals"
    assert stems["instrumental"].base_name == f"{TITLE} - Instrumental"
    assert stems["instrumental"].gain_db == pytest.approx(-2.0)


def test_the_instrumental_is_an_output_not_a_stem_key(tmp_path: Path) -> None:
    service, store, _, workspace = _service(tmp_path)
    _commit_source(store)
    _commit_separation(store)
    track = _add_track(store, workspace)

    by_key = {target.key: target for target in service.export_targets(track)}

    assert by_key["instrumental"].role == "instrumental"
    assert resolve_export_target(store, source_id=SOURCE_ID, key="instrumental") is not None
    assert resolve_export_target(store, source_id=SOURCE_ID, key="stem:instrumental") is None


def test_export_targets_adds_every_member_of_a_pitch_set(tmp_path: Path) -> None:
    service, store, _, workspace = _service(tmp_path)
    _commit_source(store)
    _commit_render(
        store,
        "render-original",
        scope="original",
        semitones=3,
        roles=("original",),
        gain_db=-1.0,
        minute=1,
    )
    _commit_render(
        store,
        "render-stems",
        scope="stems",
        semitones=-2,
        roles=("vocals", "drums", "bass", "other", "instrumental"),
        gain_db=-3.0,
        minute=2,
    )
    track = _add_track(store, workspace)

    targets = service.export_targets(track)

    by_key = {target.key: target for target in targets}
    assert set(by_key) == {
        "master",
        "render:render-original:original",
        "render:render-stems:vocals",
        "render:render-stems:drums",
        "render:render-stems:bass",
        "render:render-stems:other",
        "render:render-stems:instrumental",
    }
    assert by_key["render:render-original:original"].base_name == f"{TITLE} +3st"
    assert by_key["render:render-original:original"].label.key == "export.target.shifted"
    assert dict(by_key["render:render-original:original"].label.context) == {
        "role": "original",
        "semitones": 3,
    }
    assert by_key["render:render-stems:vocals"].base_name == f"{TITLE} - Vocals -2st"
    assert by_key["render:render-stems:vocals"].label.key == "export.target.shifted"
    assert dict(by_key["render:render-stems:vocals"].label.context) == {
        "role": "vocals",
        "semitones": -2,
    }
    assert by_key["render:render-stems:vocals"].semitones == -2
    assert by_key["render:render-stems:vocals"].gain_db == pytest.approx(-3.0)
    # Newest render set first, after the live master.
    render_keys = [target.key for target in targets if target.key.startswith("render:")]
    assert render_keys[:5] == [
        "render:render-stems:vocals",
        "render:render-stems:drums",
        "render:render-stems:bass",
        "render:render-stems:other",
        "render:render-stems:instrumental",
    ]


def test_a_speed_render_target_carries_the_pair_duration_and_name(tmp_path: Path) -> None:
    service, store, _, workspace = _service(tmp_path)
    _commit_source(store)
    _commit_render(
        store,
        "render-speed",
        scope="original",
        semitones=0,
        roles=("original",),
        gain_db=0.0,
        minute=1,
        speed_percent=90,
        duration_s=200.0,
    )
    track = _add_track(store, workspace)

    by_key = {target.key: target for target in service.export_targets(track)}
    target = by_key["render:render-speed:original"]

    assert target.speed_percent == 90
    assert target.duration_s == 200.0
    assert target.base_name == f"{TITLE} 90pct"
    assert target.semitones == 0
    assert target.label.key == "export.target.speed"
    assert dict(target.label.context) == {"role": "original", "speed": 90}


def test_the_english_target_label_keeps_100_percent_unchanged_and_names_the_pair() -> None:
    assert english_target_label("vocals") == "Vocals"
    assert english_target_label("vocals", 3) == "Vocals +3 st"
    assert english_target_label("original", 0, 90) == "Original \u00b7 90%"
    assert english_target_label("vocals", 3, 90) == "Vocals +3 st \u00b7 90%"


def test_a_version_one_render_target_uses_the_original_pair(tmp_path: Path) -> None:
    service, store, _, workspace = _service(tmp_path)
    _commit_source(store)
    _commit_render(
        store,
        "render-legacy",
        scope="original",
        semitones=3,
        roles=("original",),
        gain_db=0.0,
        minute=1,
        schema_version=1,
    )
    track = _add_track(store, workspace)

    by_key = {target.key: target for target in service.export_targets(track)}
    target = by_key["render:render-legacy:original"]

    assert target.speed_percent == 100
    assert target.duration_s is None
    assert target.base_name == f"{TITLE} +3st"


def test_export_targets_ignores_an_invalid_or_missing_render(tmp_path: Path) -> None:
    service, store, _, workspace = _service(tmp_path)
    _commit_source(store)
    _commit_render(
        store,
        "render-original",
        scope="original",
        semitones=1,
        roles=("original",),
        gain_db=0.0,
        minute=1,
    )
    (store.renders_dir / "render-original" / "original.wav").unlink()
    track = _add_track(store, workspace)

    assert [target.key for target in service.export_targets(track)] == ["master"]


def test_export_targets_for_an_unknown_track_is_empty(tmp_path: Path) -> None:
    service, _, _, _workspace = _service(tmp_path)

    assert service.export_targets("missing-track") == ()


def test_resolve_export_target_refuses_a_role_that_the_set_does_not_have(
    tmp_path: Path,
) -> None:
    service, store, _, workspace = _service(tmp_path)
    _commit_source(store)
    track = _add_track(store, workspace)

    assert resolve_export_target(store, source_id=SOURCE_ID, key="stem:vocals") is None
    assert service.export_targets(track)[0].key == "master"


def test_submit_export_uses_the_stored_template_in_the_identity_and_preview(
    tmp_path: Path,
) -> None:
    service, store, runner, workspace = _service(tmp_path)
    _commit_source(store)
    _commit_separation(store)
    track = _add_track(store, workspace)
    destination = tmp_path / "exports"
    destination.mkdir()
    template = "{output} - {track}"
    service.set_export_filename_template(template)

    service.submit_export(track, "stem:vocals", ExportFormat.WAV24, destination)

    assert runner.submitted[0].identity == (
        JobKind.EXPORT.value,
        track.track_id,  # type: ignore[attr-defined]
        "stem:vocals",
        ExportFormat.WAV24.value,
        f"template:{template}",
        str(destination),
        "normalize:none",
        "-",
    )
    preview = service.preview_export(track, "stem:vocals", ExportFormat.FLAC24, destination)
    assert preview.name == "Vocals - Song.flac"


def test_two_templates_produce_different_export_identities(tmp_path: Path) -> None:
    service, store, runner, workspace = _service(tmp_path)
    _commit_source(store)
    track = _add_track(store, workspace)
    destination = tmp_path / "exports"
    destination.mkdir()

    service.set_export_filename_template("{track} - {output}")
    service.submit_export(track, "master", ExportFormat.WAV24, destination)
    service.set_export_filename_template("{output} - {track}")
    service.submit_export(track, "master", ExportFormat.WAV24, destination)

    first, second = (job.identity for job in runner.submitted)
    assert first != second
    assert first[4] == "template:{track} - {output}"
    assert second[4] == "template:{output} - {track}"


def test_the_normalization_choice_keeps_two_exports_from_deduping(tmp_path: Path) -> None:
    service, store, runner, workspace = _service(tmp_path)
    _commit_source(store)
    track = _add_track(store, workspace)
    destination = tmp_path / "exports"
    destination.mkdir()

    service.submit_export(track, "master", ExportFormat.WAV24, destination)
    service.submit_export(track, "master", ExportFormat.WAV24, destination, normalize=True)

    first, second = (job.identity for job in runner.submitted)
    assert first != second
    assert "normalize:none" in first
    assert "normalize:peak" in second


def test_submit_export_queues_one_export_job_with_the_selection_identity(
    tmp_path: Path,
) -> None:
    service, store, runner, workspace = _service(tmp_path)
    _commit_source(store)
    track = _add_track(store, workspace)
    target = service.export_targets(track)[0]
    destination = tmp_path / "exports"
    destination.mkdir()

    job_id = service.submit_export(track, target, ExportFormat.WAV24, destination)

    assert job_id == "job-export"
    assert len(runner.submitted) == 1
    job = runner.submitted[0]
    assert job.kind is JobKind.EXPORT
    assert job.title == TITLE
    assert job.identity == (
        JobKind.EXPORT.value,
        track.track_id,  # type: ignore[attr-defined]
        "master",
        ExportFormat.WAV24.value,
        f"template:{DEFAULT_EXPORT_FILENAME_TEMPLATE}",
        str(destination),
        "normalize:none",
        "-",
    )


def test_submit_export_accepts_a_target_key_and_string_format(tmp_path: Path) -> None:
    service, store, runner, workspace = _service(tmp_path)
    _commit_source(store)
    track = _add_track(store, workspace)
    destination = tmp_path / "exports"
    destination.mkdir()

    service.submit_export(track, "master", "mp3_320", destination)

    assert runner.submitted[0].identity[2] == "master"
    assert runner.submitted[0].identity[3] == "mp3_320"


def test_submit_export_carries_the_dialog_chosen_name(tmp_path: Path) -> None:
    service, store, runner, workspace = _service(tmp_path)
    _commit_source(store)
    track = _add_track(store, workspace)
    destination = tmp_path / "exports"
    destination.mkdir()

    service.submit_export(
        track,
        "master",
        ExportFormat.FLAC24,
        destination,
        destination_name="My Mix - Vocals.flac",
    )

    assert runner.submitted[0].identity == (
        JobKind.EXPORT.value,
        track.track_id,  # type: ignore[attr-defined]
        "master",
        ExportFormat.FLAC24.value,
        f"template:{DEFAULT_EXPORT_FILENAME_TEMPLATE}",
        str(destination),
        "normalize:none",
        "My Mix - Vocals.flac",
    )


def test_a_section_export_adds_its_span_before_the_dialog_name(tmp_path: Path) -> None:
    service, store, runner, workspace = _service(tmp_path)
    _commit_source(store)
    track = _add_track(store, workspace)
    destination = tmp_path / "exports"
    destination.mkdir()
    section = Section(22_050, 66_150)

    service.submit_export(
        track,
        "master",
        ExportFormat.WAV24,
        destination,
        section=section,
    )
    service.submit_export(
        track,
        "master",
        ExportFormat.WAV24,
        destination,
        destination_name="Chosen.wav",
        section=section,
    )

    assert runner.submitted[0].identity == (
        JobKind.EXPORT.value,
        track.track_id,  # type: ignore[attr-defined]
        "master",
        ExportFormat.WAV24.value,
        f"template:{DEFAULT_EXPORT_FILENAME_TEMPLATE}",
        str(destination),
        "section:22050-66150",
        "normalize:none",
        "-",
    )
    assert runner.submitted[1].identity[-3:] == (
        "section:22050-66150",
        "normalize:none",
        "Chosen.wav",
    )


def test_submitting_a_section_export_leaves_the_session_section_untouched(
    tmp_path: Path,
) -> None:
    service, store, _runner, workspace = _service(tmp_path)
    _commit_source(store)
    track = _add_track(store, workspace)
    destination = tmp_path / "exports"
    destination.mkdir()
    live = Section(4_410, 8_820)
    service.set_section(track.track_id, "original", live)

    service.submit_export(
        track,
        "master",
        ExportFormat.WAV24,
        destination,
        section=Section(22_050, 66_150),
    )

    stored = service.section(track.track_id, "original")
    assert stored is not None
    assert (stored.start_sample, stored.end_sample) == (4_410, 8_820)


def test_submit_export_refuses_a_target_that_does_not_belong_to_the_track(
    tmp_path: Path,
) -> None:
    service, store, runner, workspace = _service(tmp_path)
    _commit_source(store)
    track = _add_track(store, workspace)
    target = resolve_export_target(store, source_id=SOURCE_ID, key="master")
    assert target is not None
    foreign = ExportJobTarget(
        source_id="another-source",
        key="master",
        role="original",
        path=target.path,
        gain_db=0.0,
        semitones=0,
        scope="master",
        render_key=None,
        title=TITLE,
    )

    with pytest.raises(StemForgeError) as raised:
        service.submit_export(
            track,
            foreign,
            ExportFormat.WAV24,
            tmp_path / "exports",
        )

    assert raised.value.code == errors.MEDIA_PROBE_FAILED
    assert runner.submitted == []


def test_submit_export_needs_a_media_engine(tmp_path: Path) -> None:
    service, store, runner, workspace = _service(tmp_path, with_media=False)
    _commit_source(store)
    track = _add_track(store, workspace)

    with pytest.raises(StemForgeError) as raised:
        service.submit_export(track, "master", ExportFormat.WAV24, tmp_path / "exports")

    assert raised.value.code == errors.INTERNAL_UNEXPECTED
    assert runner.submitted == []


def test_export_result_reads_the_finished_job_keys(tmp_path: Path) -> None:
    service, _, runner, _workspace = _service(tmp_path)
    destination = tmp_path / "exports"
    destination.mkdir()
    output = destination / "Song.wav"
    output.write_bytes(b"exported")
    runner.snapshot_value = JobSnapshot(
        job_id="job-export",
        kind=JobKind.EXPORT,
        state=JobState.SUCCEEDED,
        progress=1.0,
        stage="Writing file",
        result_keys={
            "path": str(output),
            "format": "wav24",
            "size": str(len(b"exported")),
            "duration_s": "120.0",
            "gain_db": "-1.5",
        },
    )

    result = service.export_result("job-export")

    assert isinstance(result, ExportedFile)
    assert result.path == output
    assert result.format is ExportFormat.WAV24
    assert result.size_bytes == 8
    assert result.duration_s == pytest.approx(120.0)
    assert result.gain_db == pytest.approx(-1.5)


def test_export_result_is_none_while_the_job_is_unfinished(tmp_path: Path) -> None:
    service, _, runner, _workspace = _service(tmp_path)
    runner.snapshot_value = JobSnapshot(
        job_id="job-export",
        kind=JobKind.EXPORT,
        state=JobState.RUNNING,
    )

    assert service.export_result("job-export") is None


def test_export_result_returns_none_for_an_unknown_job(tmp_path: Path) -> None:
    service, _, _, _workspace = _service(tmp_path)

    assert service.export_result("missing") is None


def test_preview_export_returns_the_next_free_name_without_writing(tmp_path: Path) -> None:
    service, store, _, workspace = _service(tmp_path)
    _commit_source(store)
    track = _add_track(store, workspace)
    destination = tmp_path / "exports"
    destination.mkdir()
    (destination / f"{TITLE}.wav").write_bytes(b"already here")

    preview = service.preview_export(track, "master", "wav24", destination)

    assert preview == destination / f"{TITLE} (2).wav"
    assert not preview.exists()
    assert list(destination.iterdir()) == [destination / f"{TITLE}.wav"]


def test_preview_export_names_the_section_and_walks_its_collisions(tmp_path: Path) -> None:
    service, store, _, workspace = _service(tmp_path)
    _commit_source(store)
    track = _add_track(store, workspace)
    destination = tmp_path / "exports"
    destination.mkdir()
    suffixed = f"{TITLE} [0m00.500s-0m01.500s]"
    (destination / f"{suffixed}.wav").write_bytes(b"already here")

    preview = service.preview_export(
        track,
        "master",
        "wav24",
        destination,
        section=Section(22_050, 66_150),
    )

    assert preview == destination / f"{suffixed} (2).wav"
    assert not preview.exists()


def test_a_section_export_freezes_an_explicit_template_in_its_identity_and_preview(
    tmp_path: Path,
) -> None:
    service, store, runner, workspace = _service(tmp_path)
    _commit_source(store)
    _commit_separation(store)
    track = _add_track(store, workspace)
    destination = tmp_path / "exports"
    destination.mkdir()
    section = Section(22_050, 66_150)
    template = "{track} - {output}[ {section}]"

    service.submit_export(
        track,
        "stem:vocals",
        ExportFormat.WAV24,
        destination,
        section=section,
        template=template,
    )

    assert runner.submitted[0].identity[-5:] == (
        f"template:{template}",
        str(destination),
        "section:22050-66150",
        "normalize:none",
        "-",
    )
    preview = service.preview_export(
        track,
        "stem:vocals",
        ExportFormat.FLAC24,
        destination,
        section=section,
        template=template,
    )
    assert preview.name == "Song - Vocals [0m00.500s-0m01.500s].flac"


def test_a_long_section_target_keeps_the_default_section_tail_inside_every_cap(
    tmp_path: Path,
) -> None:
    service, store, _, workspace = _service(tmp_path)
    _commit_source(store)
    track = _add_track(store, workspace, title="a" * 300)
    target = service.export_targets(track)[0]
    section = Section(22_050, 66_150)
    suffix = section_suffix(section.start_sample, section.end_sample)

    base = target.base_name_for(section)
    name = target.file_name(".mp3", section=section)

    assert len(base) == MAX_BASE_CHARS
    assert base.endswith(f" {suffix}")
    assert len(name.encode("utf-8")) <= MAX_FILENAME_BYTES
    assert name.endswith(f"{suffix}.mp3")


# ---------------------------------------------------------------------------
# Save original
# ---------------------------------------------------------------------------


class _ExplodingMedia:
    """A media engine that fails if Save original ever probes or encodes."""

    def __getattr__(self, name: str) -> object:
        raise AssertionError(f"Save original touched the media engine: {name}")


def test_imported_file_reports_the_native_suffix_and_size(tmp_path: Path) -> None:
    native = b"native flac bytes"
    service, store, _, workspace = _service(tmp_path)
    _commit_source(store, native=native)
    track = _add_track(store, workspace)

    imported = service.imported_file(track)

    assert imported == ImportedFile(base_name=TITLE, suffix=".flac", size_bytes=len(native))


def test_a_stored_template_never_names_the_imported_file(tmp_path: Path) -> None:
    native = b"native flac bytes"
    service, store, _, workspace = _service(tmp_path)
    _commit_source(store, native=native)
    track = _add_track(store, workspace)
    service.set_export_filename_template("{output} - {track} ({version})")

    imported = service.imported_file(track)

    assert imported == ImportedFile(base_name=TITLE, suffix=".flac", size_bytes=len(native))


def test_imported_file_is_none_without_a_native_role(tmp_path: Path) -> None:
    service, store, _, workspace = _service(tmp_path)
    _commit_source(store)
    track = _add_track(store, workspace)

    assert service.imported_file(track) is None


def test_imported_file_is_none_for_a_youtube_source(tmp_path: Path) -> None:
    service, store, _, workspace = _service(tmp_path)
    _commit_source(store, native=b"downloaded webm", origin_kind=OriginKind.YOUTUBE)
    track = _add_track(store, workspace)

    assert service.imported_file(track) is None


def test_submit_save_original_queues_its_own_job_kind_and_identity(tmp_path: Path) -> None:
    service, store, runner, workspace = _service(tmp_path)
    _commit_source(store, native=b"native flac bytes")
    track = _add_track(store, workspace)
    destination = tmp_path / "exports"
    destination.mkdir()

    job_id = service.submit_save_original(
        track,
        destination,
        destination_name="Chosen.flac",
    )

    assert job_id == "job-export"
    assert len(runner.submitted) == 1
    job = runner.submitted[0]
    assert job.kind is JobKind.SAVE_ORIGINAL
    assert job.title == TITLE
    assert job.identity == (
        JobKind.SAVE_ORIGINAL.value,
        track.track_id,
        str(destination),
        "Chosen.flac",
    )


def test_submit_save_original_never_touches_the_media_engine(tmp_path: Path) -> None:
    service, store, runner, workspace = _service(tmp_path, media=_ExplodingMedia())
    _commit_source(store, native=b"native flac bytes")
    track = _add_track(store, workspace)
    destination = tmp_path / "exports"
    destination.mkdir()

    service.submit_save_original(track, destination)

    assert len(runner.submitted) == 1
    job = runner.submitted[0]
    result = job.run(
        JobContext(
            job_id="job-export",
            kind=JobKind.SAVE_ORIGINAL,
            cancel=CancelToken(),
            log=LOG,
            update=lambda *args, **kwargs: None,
        )
    )
    assert result["path"] == str(destination / f"{TITLE}.flac")
    assert (destination / f"{TITLE}.flac").read_bytes() == b"native flac bytes"


def test_submit_save_original_refuses_a_youtube_source_before_queueing(tmp_path: Path) -> None:
    service, store, runner, workspace = _service(tmp_path)
    _commit_source(store, native=b"downloaded webm", origin_kind=OriginKind.YOUTUBE)
    track = _add_track(store, workspace)

    with pytest.raises(StemForgeError) as raised:
        service.submit_save_original(track, tmp_path)

    assert raised.value.code == errors.EXPORT_ORIGINAL_UNAVAILABLE
    assert raised.value.detail == "not_local"
    assert runner.submitted == []


def test_submit_save_original_refuses_a_missing_native_file(tmp_path: Path) -> None:
    service, store, runner, workspace = _service(tmp_path)
    _commit_source(store)
    track = _add_track(store, workspace)

    with pytest.raises(StemForgeError) as raised:
        service.submit_save_original(track, tmp_path)

    assert raised.value.code == errors.EXPORT_ORIGINAL_UNAVAILABLE
    assert raised.value.detail == "missing"
    assert runner.submitted == []


def test_save_original_result_reads_the_finished_job_keys(tmp_path: Path) -> None:
    service, _, runner, _workspace = _service(tmp_path)
    output = tmp_path / "Song.flac"
    output.write_bytes(b"original")
    runner.snapshot_value = JobSnapshot(
        job_id="job-original",
        kind=JobKind.SAVE_ORIGINAL,
        state=JobState.SUCCEEDED,
        progress=1.0,
        stage="Writing file",
        result_keys={
            "path": str(output),
            "size": str(len(b"original")),
            "sha256": hashlib.sha256(b"original").hexdigest(),
        },
    )

    result = service.save_original_result("job-original")

    assert isinstance(result, SavedOriginal)
    assert result.path == output
    assert result.size_bytes == 8
    assert result.sha256 == hashlib.sha256(b"original").hexdigest()


def test_save_original_result_is_none_while_the_job_is_unfinished(tmp_path: Path) -> None:
    service, _, runner, _workspace = _service(tmp_path)
    runner.snapshot_value = JobSnapshot(
        job_id="job-original",
        kind=JobKind.SAVE_ORIGINAL,
        state=JobState.RUNNING,
    )

    assert service.save_original_result("job-original") is None


class _TaglessMedia:
    """A fake adapter whose encoded output loses every record tag."""

    def probe(self, path: Path) -> MediaInfo:
        encoded = path.suffix == ".flac"
        return MediaInfo(
            codec="flac" if encoded else "pcm_f32le",
            sample_rate=44_100,
            channels=2,
            duration_s=2.0,
            format="flac" if encoded else "wav",
            tags={},
            bit_depth=24 if encoded else None,
        )

    def encode_export(self, src: Path, dst: Path, **kwargs: object) -> None:
        dst.write_bytes(b"encoded without tags")


class _SectionMedia:
    """A fake adapter that records the Section it was asked to encode."""

    def __init__(self, *, duration_s: float = 2.0) -> None:
        self.duration_s = duration_s
        self.calls: list[dict[str, object]] = []
        self.output_tags: dict[str, str] = {}
        self.output_duration_s = 0.0

    def probe(self, path: Path) -> MediaInfo:
        if path.stem == "export":
            return MediaInfo(
                codec="pcm_s24le",
                sample_rate=44_100,
                channels=2,
                duration_s=self.output_duration_s,
                format="wav",
                tags=dict(self.output_tags),
                bit_depth=24,
            )
        return MediaInfo(
            codec="pcm_f32le",
            sample_rate=44_100,
            channels=2,
            duration_s=self.duration_s,
            format="wav",
            tags={},
        )

    def encode_export(self, src: Path, dst: Path, **kwargs: object) -> None:
        self.calls.append({"src": src, "dst": dst, **kwargs})
        metadata = kwargs.get("metadata")
        if isinstance(metadata, CanonicalMetadata):
            self.output_tags = dict(metadata.tags())
        section = kwargs.get("section")
        duration = self.duration_s
        if isinstance(section, Section):
            duration = section_length_samples(section) / 44_100
        self.output_duration_s = duration
        dst.write_bytes(b"encoded section")


def _export_context() -> JobContext:
    def update(progress) -> None:
        del progress

    return JobContext(
        job_id="job-section",
        kind=JobKind.EXPORT,
        cancel=CancelToken(),
        log=LOG,
        update=update,
    )


def _export_section(
    store: ArtifactStore,
    media: object,
    destination: Path,
    *,
    section: Section | None,
    template: str = DEFAULT_EXPORT_FILENAME_TEMPLATE,
) -> object:
    return run_export_job(
        _export_context(),
        artifacts=store,
        media=media,  # type: ignore[arg-type]
        source_id=SOURCE_ID,
        target="master",
        fmt=ExportFormat.WAV24,
        destination_dir=destination,
        section=section,
        template=template,
    )


def test_a_section_export_is_named_measured_and_logged_from_the_section(tmp_path: Path) -> None:
    store = ArtifactStore(AppPaths.for_home(tmp_path / "home").ensure())
    _commit_source(store)
    destination = tmp_path / "exports"
    destination.mkdir()
    media = _SectionMedia()
    section = Section(22_050, 66_150)

    result = _export_section(store, media, destination, section=section)

    assert result.path.name == f"{TITLE} [0m00.500s-0m01.500s].wav"
    assert result.duration_s == pytest.approx(1.0)
    assert result.gain_db == 0.0
    assert result.manifest["section"] == {
        "start_sample": 22_050,
        "end_sample": 66_150,
        "duration_s": pytest.approx(1.0),
    }
    call = media.calls[0]
    assert call["section"] == section
    assert call["gain_db"] == 0.0


def test_a_custom_template_names_the_written_export(tmp_path: Path) -> None:
    store = ArtifactStore(AppPaths.for_home(tmp_path / "home").ensure())
    _commit_source(store)
    destination = tmp_path / "exports"
    destination.mkdir()

    result = _export_section(
        store,
        _SectionMedia(),
        destination,
        section=None,
        template="{track}[ - {output}][ - {version}]",
    )

    assert result.path.name == f"{TITLE} - Original.wav"


def test_a_section_export_checks_free_space_for_the_section_length(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from stemforge.pipeline import export_job
    from stemforge.pipeline.export_names import required_export_space

    store = ArtifactStore(AppPaths.for_home(tmp_path / "home").ensure())
    _commit_source(store)
    destination = tmp_path / "exports"
    destination.mkdir()
    requested: list[int] = []

    def record_space(path: Path, needed: int, *, floor: int = 0) -> None:
        del path, floor
        requested.append(needed)

    monkeypatch.setattr(export_job, "require_free_space", record_space)

    _export_section(
        store,
        _SectionMedia(),
        destination,
        section=Section(22_050, 66_150),
    )

    assert requested == [required_export_space(1.0)]


def test_a_section_outside_the_target_is_rejected_before_writing(tmp_path: Path) -> None:
    store = ArtifactStore(AppPaths.for_home(tmp_path / "home").ensure())
    _commit_source(store)
    destination = tmp_path / "exports"
    destination.mkdir()

    with pytest.raises(StemForgeError) as raised:
        _export_section(
            store,
            _SectionMedia(),
            destination,
            section=Section(22_050, 90_000),
        )

    assert raised.value.code == errors.MEDIA_VALIDATION_FAILED
    assert raised.value.detail == "section"
    assert list(destination.iterdir()) == []
    assert not (store.staging_dir / "job-section").exists()


def test_a_section_end_one_sample_past_the_reported_duration_is_clamped(
    tmp_path: Path,
) -> None:
    store = ArtifactStore(AppPaths.for_home(tmp_path / "home").ensure())
    _commit_source(store)
    destination = tmp_path / "exports"
    destination.mkdir()
    media = _SectionMedia()

    result = _export_section(store, media, destination, section=Section(0, 88_201))

    assert media.calls[0]["section"] == Section(0, 88_200)
    assert result.manifest["section"]["end_sample"] == 88_200
    assert result.path.name == f"{TITLE} [0m00.000s-0m02.000s].wav"


def test_a_full_export_identity_and_name_ignore_the_section_code(tmp_path: Path) -> None:
    store = ArtifactStore(AppPaths.for_home(tmp_path / "home").ensure())
    _commit_source(store)
    destination = tmp_path / "exports"
    destination.mkdir()
    media = _SectionMedia()

    result = _export_section(store, media, destination, section=None)

    assert result.path.name == f"{TITLE}.wav"
    assert "section" not in result.manifest
    assert media.calls[0]["section"] is None


def test_a_tag_verification_failure_is_coded_and_leaves_no_file(tmp_path: Path) -> None:
    store = ArtifactStore(AppPaths.for_home(tmp_path / "home").ensure())
    _commit_source(store)
    destination = tmp_path / "exports"
    destination.mkdir()

    def update(progress) -> None:
        del progress

    context = JobContext(
        job_id="job-tags",
        kind=JobKind.EXPORT,
        cancel=CancelToken(),
        log=LOG,
        update=update,
    )

    with pytest.raises(StemForgeError) as raised:
        run_export_job(
            context,
            artifacts=store,
            media=_TaglessMedia(),  # type: ignore[arg-type]
            source_id=SOURCE_ID,
            target="master",
            fmt=ExportFormat.FLAC24,
            destination_dir=destination,
        )

    assert raised.value.code == errors.MEDIA_VALIDATION_FAILED
    assert raised.value.detail == "tags"
    assert list(destination.iterdir()) == []
    assert not (store.staging_dir / "job-tags").exists()


def test_mp3_verification_covers_every_tag_field_the_writer_writes(
    tmp_path: Path,
) -> None:
    from stemforge.engines.media import CanonicalMetadata, MediaInfo
    from stemforge.pipeline import export_job

    metadata = CanonicalMetadata(
        title="Title",
        artist="Artist",
        album="Album",
        album_artist="Album Artist",
        track="1",
        disc="1",
        date="2026",
        genre="Genre",
        composer="Composer",
        copyright="Copyright",
    )
    written = dict(metadata.tags())
    reported = {
        key: value
        for key, value in written.items()
        if key not in {"album_artist", "composer", "disc"}
    }
    info = MediaInfo(
        codec="mp3",
        sample_rate=44_100,
        channels=2,
        duration_s=1.0,
        format="mp3",
        tags=reported,
    )

    media = Mock(spec=MediaTool)
    media.probe.return_value = info

    with pytest.raises(StemForgeError) as raised:
        export_job._verify_output(
            media,
            tmp_path / "out.mp3",
            export_format=ExportFormat.MP3_320,
            metadata=metadata,
        )

    assert raised.value.code == errors.MEDIA_VALIDATION_FAILED
    assert set(raised.value.context["fields"]) >= {"album_artist", "composer", "disc"}


# ---------------------------------------------------------------------------
# Batch Export
# ---------------------------------------------------------------------------


def test_export_batch_targets_uses_the_active_version_in_card_order(tmp_path: Path) -> None:
    service, store, _, workspace = _service(tmp_path)
    _commit_source(store)
    _commit_separation(store)
    _commit_render(
        store,
        "render-stems",
        scope="stems",
        semitones=2,
        roles=("vocals", "drums", "bass", "other", "instrumental"),
        gain_db=0.0,
        minute=3,
    )
    track = _add_track(store, workspace)

    original = service.export_batch_targets(track, "original")
    rendered = service.export_batch_targets(track, "render-stems")

    assert [target.key for target in original] == [
        "stem:vocals",
        "instrumental",
        "stem:drums",
        "stem:bass",
        "stem:other",
    ]
    assert [target.key for target in rendered] == [
        "render:render-stems:vocals",
        "render:render-stems:instrumental",
        "render:render-stems:drums",
        "render:render-stems:bass",
        "render:render-stems:other",
    ]


def test_export_batch_targets_cover_a_six_stem_separation_in_card_order(tmp_path: Path) -> None:
    service, store, _, workspace = _service(tmp_path)
    _commit_source(store)
    _commit_separation(
        store,
        stems=("vocals", "drums", "bass", "other", "guitar", "piano"),
    )
    track = _add_track(store, workspace)

    original = service.export_batch_targets(track, "original")

    assert [target.key for target in original] == [
        "stem:vocals",
        "instrumental",
        "stem:drums",
        "stem:bass",
        "stem:guitar",
        "stem:piano",
        "stem:other",
    ]


def test_submit_export_batch_queues_one_export_batch_job_in_plan_order(
    tmp_path: Path,
) -> None:
    service, store, runner, workspace = _service(tmp_path)
    _commit_source(store)
    _commit_separation(store)
    track = _add_track(store, workspace)
    destination = tmp_path / "exports"
    destination.mkdir()

    job_id = service.submit_export_batch(
        track,
        "original",
        ExportFormat.FLAC24,
        destination,
    )

    assert job_id == "job-export"
    assert len(runner.submitted) == 1
    job = runner.submitted[0]
    assert job.kind is JobKind.EXPORT_BATCH
    assert job.title == TITLE
    assert job.identity == (
        JobKind.EXPORT_BATCH.value,
        track.track_id,
        "original",
        ExportFormat.FLAC24.value,
        f"template:{DEFAULT_EXPORT_FILENAME_TEMPLATE}",
        str(destination),
        "normalize:none",
        "stem:vocals",
        "instrumental",
        "stem:drums",
        "stem:bass",
        "stem:other",
    )


def test_submit_export_batch_keeps_plan_order_for_a_subset(tmp_path: Path) -> None:
    service, store, runner, workspace = _service(tmp_path)
    _commit_source(store)
    _commit_separation(store)
    track = _add_track(store, workspace)
    destination = tmp_path / "exports"
    destination.mkdir()

    service.submit_export_batch(
        track,
        "original",
        ExportFormat.WAV24,
        destination,
        target_keys=("stem:other", "stem:vocals"),
    )

    assert runner.submitted[0].identity[-2:] == ("stem:vocals", "stem:other")


def test_export_batch_normalize_is_part_of_the_job_identity(tmp_path: Path) -> None:
    service, store, runner, workspace = _service(tmp_path)
    _commit_source(store)
    _commit_separation(store)
    track = _add_track(store, workspace)
    destination = tmp_path / "exports"
    destination.mkdir()

    service.submit_export_batch(track, "original", ExportFormat.WAV24, destination)
    service.submit_export_batch(
        track,
        "original",
        ExportFormat.WAV24,
        destination,
        normalize=True,
    )

    plain, normalized = runner.submitted
    assert plain.identity != normalized.identity
    assert "normalize:none" in plain.identity
    assert "normalize:peak" in normalized.identity


def test_submit_export_batch_forwards_the_full_plan_and_the_normalize_choice(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from stemforge.application.collaborators import export as export_collaborator

    service, store, runner, workspace = _service(tmp_path, media=object())
    _commit_source(store)
    _commit_separation(store)
    track = _add_track(store, workspace)
    destination = tmp_path / "exports"
    destination.mkdir()
    seen: dict[str, object] = {}

    def fake_run(ctx: JobContext, **kwargs: object) -> Mapping[str, str]:
        del ctx
        seen.update(kwargs)
        return {}

    monkeypatch.setattr(export_collaborator, "run_export_batch_job", fake_run)

    service.submit_export_batch(
        track,
        "original",
        ExportFormat.WAV24,
        destination,
        target_keys=("stem:vocals",),
        normalize=True,
    )
    context = JobContext(
        job_id="job",
        kind=JobKind.EXPORT_BATCH,
        cancel=CancelToken(),
        log=LOG,
        update=lambda progress: None,
    )
    runner.submitted[0].run(context)

    assert [target.key for target in seen["targets"]] == ["stem:vocals"]
    assert [target.key for target in seen["plan"]] == [
        "stem:vocals",
        "instrumental",
        "stem:drums",
        "stem:bass",
        "stem:other",
    ]
    assert seen["normalize_peak"] is True


def test_submit_export_batch_uses_the_stored_template_in_the_identity(
    tmp_path: Path,
) -> None:
    service, store, runner, workspace = _service(tmp_path)
    _commit_source(store)
    _commit_separation(store)
    track = _add_track(store, workspace)
    destination = tmp_path / "exports"
    destination.mkdir()
    template = "{output} - {track}"
    service.set_export_filename_template(template)

    service.submit_export_batch(track, "original", ExportFormat.WAV24, destination)

    assert runner.submitted[0].identity[4] == f"template:{template}"


def test_two_templates_produce_different_batch_identities(tmp_path: Path) -> None:
    service, store, runner, workspace = _service(tmp_path)
    _commit_source(store)
    _commit_separation(store)
    track = _add_track(store, workspace)
    destination = tmp_path / "exports"
    destination.mkdir()
    first_template = "{track} - {output}"
    second_template = "{output} - {track}"

    service.set_export_filename_template(first_template)
    service.submit_export_batch(track, "original", ExportFormat.WAV24, destination)
    service.set_export_filename_template(second_template)
    service.submit_export_batch(track, "original", ExportFormat.WAV24, destination)

    first, second = (job.identity for job in runner.submitted)
    assert first != second
    assert first[4] == f"template:{first_template}"
    assert second[4] == f"template:{second_template}"


def test_the_default_template_keeps_every_batch_name_unchanged(tmp_path: Path) -> None:
    service, store, _, workspace = _service(tmp_path)
    _commit_source(store)
    _commit_separation(store)
    _commit_render(
        store,
        "render-stems",
        scope="stems",
        semitones=3,
        roles=("vocals", "drums", "bass", "other", "instrumental"),
        gain_db=0.0,
        minute=3,
        speed_percent=90,
    )
    track = _add_track(store, workspace)

    assert [
        target.file_name(".wav") for target in service.export_batch_targets(track, "original")
    ] == [
        "Song - Vocals.wav",
        "Song - Instrumental.wav",
        "Song - Drums.wav",
        "Song - Bass.wav",
        "Song - Other.wav",
    ]
    assert [
        target.file_name(".flac") for target in service.export_batch_targets(track, "render-stems")
    ] == [
        "Song - Vocals +3st 90pct.flac",
        "Song - Instrumental +3st 90pct.flac",
        "Song - Drums +3st 90pct.flac",
        "Song - Bass +3st 90pct.flac",
        "Song - Other +3st 90pct.flac",
    ]


def test_a_custom_template_names_every_batch_target_including_a_section(
    tmp_path: Path,
) -> None:
    service, store, _, workspace = _service(tmp_path)
    _commit_source(store)
    _commit_separation(store)
    track = _add_track(store, workspace)
    section = Section(22_050, 66_150)
    template = "{track} ({output})[ {section}]"

    assert [
        target.file_name(".flac", section=section, template=template)
        for target in service.export_batch_targets(track, "original")
    ] == [
        "Song (Vocals) [0m00.500s-0m01.500s].flac",
        "Song (Instrumental) [0m00.500s-0m01.500s].flac",
        "Song (Drums) [0m00.500s-0m01.500s].flac",
        "Song (Bass) [0m00.500s-0m01.500s].flac",
        "Song (Other) [0m00.500s-0m01.500s].flac",
    ]


def test_a_queued_batch_keeps_the_template_frozen_at_submission(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from stemforge.pipeline import export_batch_job

    class Probe:
        def probe(self, path: Path) -> MediaInfo:
            del path
            return MediaInfo(
                codec="pcm_s24le",
                sample_rate=44_100,
                channels=2,
                duration_s=120.0,
                format="wav",
                tags={},
                bit_depth=24,
            )

    names: list[str] = []

    def fake_run(ctx: JobContext, **kwargs: object) -> SimpleNamespace:
        del ctx
        target = kwargs["target"]
        section = kwargs["section"]
        template = kwargs["template"]
        assert isinstance(target, ExportJobTarget)
        assert isinstance(template, str)
        assert section is None or isinstance(section, Section)
        name = target.file_name(".wav", section=section, template=template)
        names.append(name)
        return SimpleNamespace(path=tmp_path / "exports" / name)

    service, store, runner, workspace = _service(tmp_path, media=Probe())
    _commit_source(store)
    _commit_separation(store)
    track = _add_track(store, workspace)
    destination = tmp_path / "exports"
    destination.mkdir()
    monkeypatch.setattr(export_batch_job, "run_export_job", fake_run)

    first_template = "{output} - {track}"
    service.set_export_filename_template(first_template)
    job_id = service.submit_export_batch(
        track,
        "original",
        ExportFormat.WAV24,
        destination,
    )
    job = runner.submitted[0]
    service.set_export_filename_template("{track} ({output})")

    def update(progress) -> None:
        del progress

    job.run(
        JobContext(
            job_id=job_id,
            kind=JobKind.EXPORT_BATCH,
            cancel=CancelToken(),
            log=LOG,
            update=update,
        )
    )

    assert job.identity[4] == f"template:{first_template}"
    assert names == [
        "Vocals - Song.wav",
        "Instrumental - Song.wav",
        "Drums - Song.wav",
        "Bass - Song.wav",
        "Other - Song.wav",
    ]


def test_a_section_batch_puts_one_shared_span_before_the_target_keys(tmp_path: Path) -> None:
    service, store, runner, workspace = _service(tmp_path)
    _commit_source(store)
    _commit_separation(store)
    track = _add_track(store, workspace)
    destination = tmp_path / "exports"
    destination.mkdir()
    section = Section(22_050, 66_150)

    service.submit_export_batch(
        track,
        "original",
        ExportFormat.WAV24,
        destination,
        target_keys=("stem:other", "stem:vocals"),
        section=section,
    )

    assert runner.submitted[0].identity == (
        JobKind.EXPORT_BATCH.value,
        track.track_id,
        "original",
        ExportFormat.WAV24.value,
        f"template:{DEFAULT_EXPORT_FILENAME_TEMPLATE}",
        str(destination),
        "section:22050-66150",
        "normalize:none",
        "stem:vocals",
        "stem:other",
    )


def test_a_section_batch_seeds_each_item_with_the_section_duration(tmp_path: Path) -> None:
    service, store, _runner, workspace = _service(tmp_path)
    _commit_source(store)
    _commit_separation(store)
    track = _add_track(store, workspace)
    destination = tmp_path / "exports"
    destination.mkdir()

    job_id = service.submit_export_batch(
        track,
        "original",
        ExportFormat.WAV24,
        destination,
        section=Section(22_050, 66_150),
    )

    result = service.export_batch_result(job_id)

    assert result is not None
    assert [item.duration_s for item in result.items] == [1.0] * 5


def test_submit_export_batch_refuses_the_original_or_a_missing_target(
    tmp_path: Path,
) -> None:
    service, store, runner, workspace = _service(tmp_path)
    _commit_source(store)
    _commit_separation(store)
    track = _add_track(store, workspace)
    destination = tmp_path / "exports"
    destination.mkdir()

    with pytest.raises(StemForgeError) as raised:
        service.submit_export_batch(
            track,
            "original",
            ExportFormat.WAV24,
            destination,
            target_keys=("master",),
        )

    assert raised.value.code == errors.MEDIA_PROBE_FAILED
    assert runner.submitted == []


def test_submit_export_batch_refuses_a_version_with_fewer_than_one_output(
    tmp_path: Path,
) -> None:
    service, store, runner, workspace = _service(tmp_path)
    _commit_source(store)
    track = _add_track(store, workspace)

    with pytest.raises(StemForgeError) as raised:
        service.submit_export_batch(
            track,
            "original",
            ExportFormat.WAV24,
            tmp_path / "exports",
        )

    assert raised.value.code == errors.INTERNAL_UNEXPECTED
    assert runner.submitted == []


def test_the_batch_outcome_exists_before_the_job_runs(tmp_path: Path) -> None:
    service, store, _, workspace = _service(tmp_path)
    _commit_source(store)
    _commit_separation(store)
    track = _add_track(store, workspace)
    destination = tmp_path / "exports"
    destination.mkdir()

    job_id = service.submit_export_batch(
        track,
        "original",
        ExportFormat.WAV24,
        destination,
    )
    result = service.export_batch_result(job_id)

    assert result is not None
    assert result.track_id == track.track_id
    assert result.source_id == SOURCE_ID
    assert result.version_key == "original"
    assert result.format is ExportFormat.WAV24
    assert result.destination_dir == destination
    assert [item.key for item in result.items] == [
        "stem:vocals",
        "instrumental",
        "stem:drums",
        "stem:bass",
        "stem:other",
    ]
    assert all(item.state is ExportBatchItemState.NOT_EXPORTED for item in result.items)
    assert result.written == ()
    assert result.remaining_keys == tuple(item.key for item in result.items)


def test_export_batch_result_is_none_for_an_unknown_job(tmp_path: Path) -> None:
    service, _, _, _workspace = _service(tmp_path)

    assert service.export_batch_result("missing") is None


def test_a_batch_submission_without_media_is_coded_internal(tmp_path: Path) -> None:
    service, store, runner, workspace = _service(tmp_path, with_media=False)
    _commit_source(store)
    _commit_separation(store)
    track = _add_track(store, workspace)

    with pytest.raises(StemForgeError) as raised:
        service.submit_export_batch(
            track,
            "original",
            ExportFormat.WAV24,
            tmp_path / "exports",
        )

    assert raised.value.code == errors.INTERNAL_UNEXPECTED
    assert runner.submitted == []


def test_the_batch_run_writes_outcomes_into_the_service_record(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from stemforge.domain.cancellation import CancelToken
    from stemforge.engines.media import MediaInfo
    from stemforge.jobs.job import JobContext
    from stemforge.pipeline import export_batch_job

    class Probe:
        def probe(self, path: Path) -> MediaInfo:
            del path
            return MediaInfo(
                codec="pcm_s24le",
                sample_rate=44_100,
                channels=2,
                duration_s=120.0,
                format="wav",
                tags={},
                bit_depth=24,
            )

    def fake_run(ctx: JobContext, **kwargs: object) -> SimpleNamespace:
        del ctx
        target = kwargs["target"]
        assert isinstance(target, ExportJobTarget)
        return SimpleNamespace(path=Path("/exports") / f"{target.key}.wav")

    service, store, runner, workspace = _service(tmp_path, media=Probe())
    _commit_source(store)
    _commit_separation(store)
    track = _add_track(store, workspace)
    destination = tmp_path / "exports"
    destination.mkdir()
    monkeypatch.setattr(export_batch_job, "run_export_job", fake_run)

    job_id = service.submit_export_batch(
        track,
        "original",
        ExportFormat.WAV24,
        destination,
    )
    job = runner.submitted[0]

    def update(progress) -> None:
        del progress

    job.run(
        JobContext(
            job_id=job_id,
            kind=JobKind.EXPORT_BATCH,
            cancel=CancelToken(),
            log=LOG,
            update=update,
        )
    )
    result = service.export_batch_result(job_id)

    assert result is not None
    assert [item.state for item in result.items] == [ExportBatchItemState.WRITTEN] * 5
    assert [item.label.key for item in result.items] == [
        "role.vocals",
        "role.instrumental",
        "role.drums",
        "role.bass",
        "role.other",
    ]
    assert [dict(item.label.context) for item in result.items] == [{}] * 5
    assert [item.path.name for item in result.written] == [
        "stem:vocals.wav",
        "instrumental.wav",
        "stem:drums.wav",
        "stem:bass.wav",
        "stem:other.wav",
    ]


def test_batch_retry_keys_include_every_failed_item() -> None:
    result = ExportBatchResult(
        track_id="track",
        source_id="source",
        version_key="original",
        format=ExportFormat.WAV24,
        destination_dir=Path("/exports"),
        items=(
            ExportBatchItem(
                "stem:vocals",
                ExportBatchItemState.WRITTEN,
                label=LabelRef(key="role.vocals"),
            ),
            ExportBatchItem(
                "instrumental",
                ExportBatchItemState.FAILED,
                label=LabelRef(key="role.instrumental"),
            ),
            ExportBatchItem(
                "stem:drums",
                ExportBatchItemState.NOT_EXPORTED,
                label=LabelRef(key="role.drums"),
            ),
        ),
    )

    # A vanished target is worth retrying after a fresh Separation, so the
    # failed set is not filtered by the error's retryable flag.
    assert result.retry_keys == ("instrumental",)
    assert result.remaining_keys == ("instrumental", "stem:drums")


def _mixer(roles=("vocals", "drums", "bass", "other")) -> MixerState:
    return MixerState.neutral(roles)


def test_mixdown_availability_requires_a_media_engine_and_stems(tmp_path: Path) -> None:
    service, store, _, workspace = _service(tmp_path)
    _commit_source(store)
    _commit_separation(store)
    track = _add_track(store, workspace)

    assert service.mixdown_available(track, "original") is True
    assert service.mixdown_available(track, "render-without-stems") is False


def test_mixdown_availability_is_false_without_a_media_engine(tmp_path: Path) -> None:
    service, store, _, workspace = _service(tmp_path, with_media=False)
    _commit_source(store)
    _commit_separation(store)
    track = _add_track(store, workspace)

    assert service.mixdown_available(track, "original") is False


def test_freezing_a_mixdown_captures_the_version_and_balance(tmp_path: Path) -> None:
    service, store, _, workspace = _service(tmp_path)
    _commit_source(store)
    _commit_separation(store, gain_db=-2.0)
    track = _add_track(store, workspace)
    state = _mixer().with_channel(
        "vocals",
        MixerChannelState(gain_db=1.5, muted=False, soloed=True),
    )

    snapshot = service.freeze_mixdown(track, "original", state, None)

    assert isinstance(snapshot, MixdownSnapshot)
    assert snapshot.track_id == track.track_id
    assert snapshot.source_id == SOURCE_ID
    assert snapshot.version_key == "original"
    assert snapshot.title == TITLE
    assert (snapshot.semitones, snapshot.speed_percent) == (0, 100)
    assert [channel.role for channel in snapshot.channels] == [
        "vocals",
        "drums",
        "bass",
        "other",
    ]
    assert snapshot.channels[0].gain_db == 1.5
    assert snapshot.channels[0].soloed is True
    assert snapshot.audible_roles == ("vocals",)
    assert snapshot.fingerprint
    assert snapshot.duration_s == 120.0
    assert snapshot.base_name == f"{TITLE} - Mixdown"
    assert snapshot.target_key == "mixdown:original"


def test_freezing_a_section_mixdown_names_the_boundaries(tmp_path: Path) -> None:
    service, store, _, workspace = _service(tmp_path)
    _commit_source(store)
    _commit_separation(store)
    track = _add_track(store, workspace)
    section = Section(1_995_525, 3_087_000)

    snapshot = service.freeze_mixdown(track, "original", _mixer(), section)

    assert snapshot is not None
    assert snapshot.base_name == f"{TITLE} - Mixdown [0m45.250s-1m10.000s]"


def test_freezing_a_render_mixdown_reads_its_pitch_and_speed(tmp_path: Path) -> None:
    service, store, _, workspace = _service(tmp_path)
    _commit_source(store)
    _commit_separation(store)
    key = _commit_render(
        store,
        "render-stems-3-90",
        scope="stems",
        semitones=3,
        roles=("vocals", "drums", "bass", "other"),
        gain_db=-1.0,
        minute=1,
        speed_percent=90,
        duration_s=118.0,
    )
    track = _add_track(store, workspace)

    snapshot = service.freeze_mixdown(track, key, _mixer(), None)

    assert snapshot is not None
    assert (snapshot.semitones, snapshot.speed_percent) == (3, 90)
    assert snapshot.duration_s == 118.0
    assert snapshot.base_name == f"{TITLE} - Mixdown +3st 90pct"


def test_freezing_a_version_without_stems_returns_none(tmp_path: Path) -> None:
    service, store, _, workspace = _service(tmp_path)
    _commit_source(store)
    track = _add_track(store, workspace)

    assert service.freeze_mixdown(track, "original", _mixer(), None) is None


def test_submitting_a_mixdown_refuses_an_empty_audible_set(tmp_path: Path) -> None:
    service, store, runner, workspace = _service(tmp_path)
    _commit_source(store)
    _commit_separation(store)
    track = _add_track(store, workspace)
    snapshot = service.freeze_mixdown(track, "original", _mixer(), None)
    assert snapshot is not None
    muted = replace(
        snapshot,
        channels=tuple(
            MixdownChannel(role=channel.role, gain_db=0.0, muted=True, soloed=False)
            for channel in snapshot.channels
        ),
    )

    with pytest.raises(StemForgeError) as raised:
        service.submit_mixdown(track, muted, ExportFormat.WAV24, tmp_path / "dest")

    assert raised.value.code == errors.EXPORT_MIXDOWN_SILENT
    assert runner.submitted == []


def test_submitting_a_mixdown_requires_a_media_engine(tmp_path: Path) -> None:
    service, store, runner, workspace = _service(tmp_path, with_media=False)
    _commit_source(store)
    _commit_separation(store)
    track = _add_track(store, workspace)
    snapshot = service.freeze_mixdown(track, "original", _mixer(), None)
    assert snapshot is not None

    with pytest.raises(StemForgeError) as raised:
        service.submit_mixdown(track, snapshot, ExportFormat.WAV24, tmp_path / "dest")

    assert raised.value.code == errors.INTERNAL_UNEXPECTED
    assert runner.submitted == []


def test_a_mixdown_snapshot_for_another_track_is_refused(tmp_path: Path) -> None:
    service, store, runner, workspace = _service(tmp_path)
    _commit_source(store)
    _commit_separation(store)
    track = _add_track(store, workspace)
    snapshot = service.freeze_mixdown(track, "original", _mixer(), None)
    assert snapshot is not None
    foreign = replace(snapshot, track_id="another-track")

    with pytest.raises(KeyError):
        service.submit_mixdown(track, foreign, ExportFormat.WAV24, tmp_path / "dest")

    assert runner.submitted == []


def test_mixdown_identity_tracks_the_frozen_balance_and_target(tmp_path: Path) -> None:
    service, store, runner, workspace = _service(tmp_path)
    _commit_source(store)
    _commit_separation(store)
    track = _add_track(store, workspace)
    neutral = service.freeze_mixdown(track, "original", _mixer(), None)
    assert neutral is not None
    boosted = service.freeze_mixdown(
        track,
        "original",
        _mixer().with_channel("drums", MixerChannelState(gain_db=2.0)),
        None,
    )
    assert boosted is not None
    section = Section(44_100, 88_200)
    sectioned = service.freeze_mixdown(track, "original", _mixer(), section)
    assert sectioned is not None

    first = service.submit_mixdown(track, neutral, ExportFormat.WAV24, tmp_path / "one")
    second = service.submit_mixdown(track, neutral, ExportFormat.WAV24, tmp_path / "one")
    service.submit_mixdown(track, boosted, ExportFormat.WAV24, tmp_path / "one")
    service.submit_mixdown(track, neutral, ExportFormat.FLAC24, tmp_path / "one")
    service.submit_mixdown(track, sectioned, ExportFormat.WAV24, tmp_path / "one")
    service.submit_mixdown(
        track,
        neutral,
        ExportFormat.WAV24,
        tmp_path / "one",
        destination_name="Chosen.wav",
    )
    service.submit_mixdown(track, neutral, ExportFormat.WAV24, tmp_path / "two")

    identities = [job.identity for job in runner.submitted]
    assert identities[0] == identities[1]
    assert len({identities[index] for index in (0, 2, 3, 4, 5, 6)}) == 6
    assert first == second


def test_mixdown_identity_carries_the_template_after_the_format(tmp_path: Path) -> None:
    service, store, runner, workspace = _service(tmp_path)
    _commit_source(store)
    _commit_separation(store)
    track = _add_track(store, workspace)
    snapshot = service.freeze_mixdown(track, "original", _mixer(), None)
    assert snapshot is not None
    section = Section(44_100, 88_200)
    sectioned = service.freeze_mixdown(track, "original", _mixer(), section)
    assert sectioned is not None
    destination = tmp_path / "dest"
    first_template = "{track} - {output}"
    second_template = "{output} - {track}"

    service.submit_mixdown(
        track,
        snapshot,
        ExportFormat.WAV24,
        destination,
        template=first_template,
    )
    service.submit_mixdown(
        track,
        snapshot,
        ExportFormat.WAV24,
        destination,
        template=second_template,
    )
    service.submit_mixdown(
        track,
        sectioned,
        ExportFormat.WAV24,
        destination,
        template=first_template,
    )
    stored_template = "{output} - {version}"
    service.set_export_filename_template(stored_template)
    service.submit_mixdown(track, snapshot, ExportFormat.WAV24, destination)

    first, second, with_section, stored = (job.identity for job in runner.submitted)
    assert first[-4:] == (
        f"template:{first_template}",
        str(destination),
        "normalize:none",
        "-",
    )
    assert second[-4:] == (
        f"template:{second_template}",
        str(destination),
        "normalize:none",
        "-",
    )
    assert with_section[-5:] == (
        f"template:{first_template}",
        str(destination),
        "section:44100-88200",
        "normalize:none",
        "-",
    )
    assert stored[-4:] == (
        f"template:{stored_template}",
        str(destination),
        "normalize:none",
        "-",
    )
    assert first != second


def test_the_mixdown_normalization_choice_keeps_two_jobs_from_deduping(
    tmp_path: Path,
) -> None:
    service, store, runner, workspace = _service(tmp_path)
    _commit_source(store)
    _commit_separation(store)
    track = _add_track(store, workspace)
    snapshot = service.freeze_mixdown(track, "original", _mixer(), None)
    assert snapshot is not None
    destination = tmp_path / "dest"

    first = service.submit_mixdown(track, snapshot, ExportFormat.WAV24, destination)
    second = service.submit_mixdown(track, snapshot, ExportFormat.WAV24, destination)
    service.submit_mixdown(
        track,
        snapshot,
        ExportFormat.WAV24,
        destination,
        normalize=True,
    )

    assert first == second
    identities = [job.identity for job in runner.submitted]
    assert identities[0] == identities[1]
    assert identities[0][-2:] == ("normalize:none", "-")
    assert identities[2][-2:] == ("normalize:peak", "-")
    assert identities[0] != identities[2]
