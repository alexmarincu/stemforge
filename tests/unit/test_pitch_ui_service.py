"""The Pitch UI's application seams: tab order, scope lookup, set selection.

The UI never derives a render key or reads a manifest itself; these
tests pin the service contract it uses instead. Everything here is headless:
the artifact store is real under ``tmp_path`` and no engine runs.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from tests.unit.artifact_fixtures import commit_source as _shared_commit_source
from tests.unit.artifact_fixtures import file_entry as _file_entry

from stemforge.application import ServiceEngines, WorkspaceService
from stemforge.artifacts import ArtifactStore
from stemforge.domain.cancellation import CancelToken
from stemforge.domain.models import (
    OriginKind,
    RenderScope,
    Source,
    SourceMetadata,
    Track,
)
from stemforge.domain.waveform import WAVEFORM_BUCKET_COUNT
from stemforge.domain.workspace import Workspace
from stemforge.engines.media import MediaInfo, WaveformMeasurement
from stemforge.errors import StemForgeError
from stemforge.jobs.runner import JobRunner
from stemforge.platform.paths import AppPaths
from stemforge.settings import SettingsStore
from stemforge.ui import formatting

SOURCE_ID = "source-pitch-ui"
TRACK_ID = "track-pitch-ui"


# ---------------------------------------------------------------------------
# Artifact helpers
# ---------------------------------------------------------------------------


def _commit_source(store: ArtifactStore, source_id: str = SOURCE_ID) -> None:
    _shared_commit_source(store, source_id)


def _commit_separation(
    store: ArtifactStore,
    source_id: str = SOURCE_ID,
    *,
    version: str = "v1",
    stems: tuple[str, ...] = ("vocals", "drums", "bass", "other"),
) -> dict[str, str]:
    """Commit the model's stems and return their role -> sha256 map."""
    _commit_source(store, source_id)
    staging = store.stage(f"job-stems-{source_id}-{version}")
    hashes: dict[str, str] = {}
    files: list[Mapping[str, object]] = []
    for role in stems:
        data = f"{version}-{role}-audio".encode()
        name = f"{role}.wav"
        (staging / name).write_bytes(data)
        hashes[role] = hashlib.sha256(data).hexdigest()
        files.append(_file_entry(name, role, data))
        preview = f"{role}-preview-{version}".encode()
        preview_name = f"{role}_preview.mp3"
        (staging / preview_name).write_bytes(preview)
        files.append(_file_entry(preview_name, f"{role}_preview", preview))
    manifest = {
        "schema_version": 1,
        "kind": "separation",
        "source_id": source_id,
        "stems": list(stems),
        "files": files,
    }
    store.commit_separation(staging, source_id, manifest)
    return hashes


def _commit_render(
    store: ArtifactStore,
    source_id: str,
    *,
    semitones: int,
    scope: str,
    speed_percent: int = 100,
    duration_s: float | None = None,
    schema_version: int = 2,
    created_at: datetime | None = None,
    inputs: Mapping[str, str] | None = None,
    tag: str | None = None,
    roles: tuple[str, ...] = ("vocals", "drums", "bass", "other", "instrumental"),
) -> str:
    key = f"render-{scope}-{semitones:+d}".replace("+", "p").replace("-", "m")
    if speed_percent != 100:
        key += f"-s{speed_percent}"
    if tag is not None:
        key += f"-{tag}"
    staging = store.stage(f"job-render-{key}")
    files: list[Mapping[str, object]] = []
    if scope == "original":
        data = f"render-master-{semitones}-{speed_percent}".encode()
        (staging / "original.wav").write_bytes(data)
        files.append(_file_entry("original.wav", "original", data))
        preview = f"render-master-preview-{semitones}-{speed_percent}".encode()
        (staging / "original_preview.mp3").write_bytes(preview)
        files.append(_file_entry("original_preview.mp3", "original_preview", preview))
    else:
        for role in roles:
            data = f"render-stems-{semitones}-{speed_percent}-{role}".encode()
            (staging / f"{role}.wav").write_bytes(data)
            files.append(_file_entry(f"{role}.wav", role, data))
            preview = f"render-stems-preview-{semitones}-{speed_percent}-{role}".encode()
            (staging / f"{role}_preview.mp3").write_bytes(preview)
            files.append(_file_entry(f"{role}_preview.mp3", f"{role}_preview", preview))
    manifest: dict[str, object] = {
        "schema_version": schema_version,
        "kind": "render",
        "render_key": key,
        "source_id": source_id,
        "scope": scope,
        "semitones": semitones,
        "speed_percent": speed_percent,
        "gain_db": 0.0,
        "files": files,
    }
    if duration_s is not None:
        manifest["duration_s"] = duration_s
    if created_at is not None:
        manifest["created_at"] = created_at.isoformat()
        manifest["semitones"] = semitones
    if inputs is not None:
        manifest["inputs"] = [
            {"role": role, "artifact": f"stems/{role}.wav", "sha256": digest}
            for role, digest in inputs.items()
        ]
    store.commit_render(staging, key, manifest)
    return key


def _track(source_id: str = SOURCE_ID) -> Track:
    source = Source(
        source_id=source_id,
        origin="/music/song.wav",
        origin_kind=OriginKind.FILE,
        metadata=SourceMetadata(
            title="Song",
            duration_s=180.0,
            sample_rate=44_100,
            channels=2,
        ),
    )
    return Track(track_id=TRACK_ID, source=source, title="Song")


def _service(
    tmp_path: Path,
    *,
    engines: ServiceEngines | None = None,
    workspace: Workspace | None = None,
) -> tuple[WorkspaceService, ArtifactStore]:
    paths = AppPaths.for_home(tmp_path / "home").ensure()
    settings = SettingsStore(paths)
    store = ArtifactStore(paths)
    service = WorkspaceService(
        settings,
        paths=paths,
        artifacts=store,
        runner=JobRunner(paths=paths),
        engines=engines if engines is not None else ServiceEngines(),
        workspace=workspace,
    )
    return service, store


# ---------------------------------------------------------------------------
# Tab order and labels
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_pitch_sets_follow_creation_order_oldest_first(tmp_path: Path) -> None:
    service, store = _service(tmp_path)
    _commit_source(store)
    start = datetime(2026, 11, 17, 12, 0, tzinfo=UTC)
    newest = _commit_render(
        store, SOURCE_ID, semitones=-2, scope="original", created_at=start + timedelta(minutes=2)
    )
    oldest = _commit_render(store, SOURCE_ID, semitones=3, scope="original", created_at=start)
    middle = _commit_render(
        store, SOURCE_ID, semitones=5, scope="original", created_at=start + timedelta(minutes=1)
    )

    sets = service.pitch_sets(_track())

    assert [item.render_key for item in sets] == [oldest, middle, newest]
    assert [item.semitones for item in sets] == [3, 5, -2]


@pytest.mark.unit
def test_a_single_scope_label_stays_bare_and_a_collision_adds_master_and_stems(
    tmp_path: Path,
) -> None:
    service, store = _service(tmp_path)
    _commit_source(store)
    _commit_separation(store)
    _commit_render(store, SOURCE_ID, semitones=3, scope="original")

    (single,) = service.pitch_sets(_track())
    assert single.label.key == "pitch.render.shift"
    assert dict(single.label.context) == {"semitones": 3}
    assert formatting.label_text(single.label) == "+3"

    _commit_render(store, SOURCE_ID, semitones=3, scope="stems")

    labels = [formatting.label_text(item.label) for item in service.pitch_sets(_track())]
    assert labels == ["+3 master", "+3 stems"]
    assert len(set(labels)) == 2
    assert [item.label.key for item in service.pitch_sets(_track())] == [
        "pitch.render.master",
        "pitch.render.stems",
    ]


@pytest.mark.unit
def test_a_non_neutral_speed_label_names_only_the_transformed_dimensions(
    tmp_path: Path,
) -> None:
    service, store = _service(tmp_path)
    _commit_source(store)
    _commit_render(store, SOURCE_ID, semitones=0, scope="original", speed_percent=90)
    _commit_render(store, SOURCE_ID, semitones=3, scope="original", speed_percent=90)

    labels = [item.label for item in service.pitch_sets(_track())]

    assert [formatting.label_text(item) for item in labels] == ["90%", "+3 · 90%"]
    assert [item.key for item in labels] == ["pitch.render.speed", "pitch.render.shift_speed"]
    assert dict(labels[0].context) == {"semitones": 0, "speed": 90}
    assert dict(labels[1].context) == {"semitones": 3, "speed": 90}


@pytest.mark.unit
def test_three_pairs_and_the_original_are_four_distinct_labels(tmp_path: Path) -> None:
    service, store = _service(tmp_path)
    _commit_source(store)
    _commit_render(store, SOURCE_ID, semitones=3, scope="original")
    _commit_render(store, SOURCE_ID, semitones=3, scope="original", speed_percent=90)
    _commit_render(store, SOURCE_ID, semitones=0, scope="original", speed_percent=90)

    labels = [formatting.label_text(item.label) for item in service.pitch_sets(_track())]

    assert labels == ["+3", "+3 · 90%", "90%"]
    assert len(set(labels)) == len(labels)
    assert formatting.display_label("common.original") == "Original"
    assert "Original" not in labels


@pytest.mark.unit
def test_a_different_speed_at_one_semitone_does_not_force_a_scope_qualifier(
    tmp_path: Path,
) -> None:
    service, store = _service(tmp_path)
    _commit_source(store)
    _commit_separation(store)
    _commit_render(store, SOURCE_ID, semitones=3, scope="original")
    _commit_render(store, SOURCE_ID, semitones=3, scope="stems", speed_percent=90)

    labels = [formatting.label_text(item.label) for item in service.pitch_sets(_track())]

    assert labels == ["+3", "+3 · 90%"]


@pytest.mark.unit
def test_a_speed_collision_keeps_the_master_and_stems_qualifier(tmp_path: Path) -> None:
    service, store = _service(tmp_path)
    _commit_source(store)
    _commit_separation(store)
    _commit_render(store, SOURCE_ID, semitones=0, scope="original", speed_percent=90)
    _commit_render(store, SOURCE_ID, semitones=0, scope="stems", speed_percent=90)

    labels = [formatting.label_text(item.label) for item in service.pitch_sets(_track())]

    assert labels == ["90% master", "90% stems"]


@pytest.mark.unit
def test_a_non_colliding_stems_set_is_not_relabelled(tmp_path: Path) -> None:
    service, store = _service(tmp_path)
    _commit_source(store)
    _commit_separation(store)
    _commit_render(store, SOURCE_ID, semitones=4, scope="stems")

    (item,) = service.pitch_sets(_track())

    assert formatting.label_text(item.label) == "+4"
    assert item.label.key == "pitch.render.shift"
    assert dict(item.label.context) == {"semitones": 4}
    assert item.scope is RenderScope.STEMS


# ---------------------------------------------------------------------------
# Scope lookup and set selection
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_scope_lookup_never_returns_the_other_scope_at_the_same_semitone(
    tmp_path: Path,
) -> None:
    service, store = _service(tmp_path)
    _commit_source(store)
    _commit_separation(store)
    master = _commit_render(store, SOURCE_ID, semitones=3, scope="original")
    stems = _commit_render(store, SOURCE_ID, semitones=3, scope="stems")

    master_set = service.pitch_set(_track(), 3, RenderScope.ORIGINAL)
    stems_set = service.pitch_set(_track(), 3, "stems")

    assert master_set is not None
    assert master_set.render_key == master
    assert stems_set is not None
    assert stems_set.render_key == stems
    assert master_set.render_key != stems_set.render_key
    assert service.pitch_set(_track(), 4, RenderScope.ORIGINAL) is None


@pytest.mark.unit
def test_pitch_lookup_distinguishes_the_speed_at_one_semitone_and_scope(
    tmp_path: Path,
) -> None:
    service, store = _service(tmp_path)
    _commit_source(store)
    neutral = _commit_render(store, SOURCE_ID, semitones=3, scope="original")
    slowed = _commit_render(
        store,
        SOURCE_ID,
        semitones=3,
        scope="original",
        speed_percent=90,
        duration_s=200.0,
    )

    default_set = service.pitch_set(_track(), 3, RenderScope.ORIGINAL)
    slowed_set = service.pitch_set(_track(), 3, RenderScope.ORIGINAL, speed_percent=90)

    assert default_set is not None
    assert default_set.render_key == neutral
    assert default_set.speed_percent == 100
    assert slowed_set is not None
    assert slowed_set.render_key == slowed
    assert slowed_set.speed_percent == 90
    assert slowed_set.duration_s == 200.0
    assert service.pitch_set(_track(), 3, RenderScope.ORIGINAL, speed_percent=95) is None


@pytest.mark.unit
def test_zero_semitones_is_a_render_at_a_non_neutral_speed_only(tmp_path: Path) -> None:
    service, store = _service(tmp_path)
    _commit_source(store)
    slowed = _commit_render(
        store,
        SOURCE_ID,
        semitones=0,
        scope="original",
        speed_percent=90,
        duration_s=200.0,
    )

    found = service.pitch_set(_track(), 0, RenderScope.ORIGINAL, speed_percent=90)

    assert found is not None
    assert found.render_key == slowed
    assert service.pitch_set(_track(), 0, RenderScope.ORIGINAL) is None


@pytest.mark.unit
def test_stems_availability_is_reported_for_the_scope_action(tmp_path: Path) -> None:
    service, store = _service(tmp_path)
    _commit_source(store)

    assert service.has_separation(_track()) is False
    _commit_separation(store)
    assert service.has_separation(_track()) is True


# ---------------------------------------------------------------------------
# Preview targets
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_a_master_set_previews_its_original_and_a_stems_set_its_instrumental(
    tmp_path: Path,
) -> None:
    service, store = _service(tmp_path)
    _commit_source(store)
    _commit_separation(store)
    master = _commit_render(store, SOURCE_ID, semitones=3, scope="original")
    stems = _commit_render(store, SOURCE_ID, semitones=3, scope="stems")
    track = _track()

    master_target = service.pitch_preview_target(track, master)
    stems_target = service.pitch_preview_target(track, stems)

    assert master_target is not None
    assert master_target.url == f"/media/renders/{master}/original_preview.mp3"
    assert master_target.label.key == "pitch.render.master"
    assert dict(master_target.label.context) == {"semitones": 3}
    assert stems_target is not None
    assert stems_target.url == f"/media/renders/{stems}/instrumental_preview.mp3"
    assert stems_target.label.key == "pitch.render.stems"
    assert dict(stems_target.label.context) == {"semitones": 3}
    assert master_target.key != stems_target.key
    assert service.pitch_preview_target(track, "missing-render") is None


# ---------------------------------------------------------------------------
# Re-separation staleness
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_old_stems_sets_stay_listed_but_are_marked_and_not_offered_for_the_new_stems(
    tmp_path: Path,
) -> None:
    service, store = _service(tmp_path)
    first_hashes = _commit_separation(store, version="v1")
    old = _commit_render(
        store,
        SOURCE_ID,
        semitones=3,
        scope="stems",
        inputs=first_hashes,
    )
    fresh_before = service.pitch_set(_track(), 3, RenderScope.STEMS)
    assert fresh_before is not None
    assert fresh_before.render_key == old

    second_hashes = _commit_separation(store, version="v2")
    after_reseparation = service.pitch_sets(_track())
    assert [item.render_key for item in after_reseparation] == [old]
    assert after_reseparation[0].based_on_earlier_separation is True
    # The old set is no longer a cache hit for the current Stems, so Render is
    # offered instead of Open.
    assert service.pitch_set(_track(), 3, RenderScope.STEMS) is None

    new = _commit_render(
        store,
        SOURCE_ID,
        semitones=3,
        scope="stems",
        inputs=second_hashes,
        tag="v2",
    )
    sets = service.pitch_sets(_track())

    assert [item.render_key for item in sets] == [old, new]
    assert [item.based_on_earlier_separation for item in sets] == [True, False]
    selected = service.pitch_set(_track(), 3, RenderScope.STEMS)
    assert selected is not None
    assert selected.render_key == new


@pytest.mark.unit
def test_a_master_set_is_never_based_on_an_earlier_separation(tmp_path: Path) -> None:
    service, store = _service(tmp_path)
    _commit_source(store)
    _commit_render(store, SOURCE_ID, semitones=3, scope="original")
    _commit_separation(store, version="v1")

    (item,) = service.pitch_sets(_track())

    assert item.based_on_earlier_separation is False


# ---------------------------------------------------------------------------
# Render submission
# ---------------------------------------------------------------------------


class _FakePitch:
    version = "4.0.0-test"


class _RecordingPitch:
    """A Render engine that records the files it shifts and sums."""

    version = "4.0.0-test"

    def __init__(self) -> None:
        self.shifted: list[str] = []
        self.sums: list[list[str]] = []
        self.pairs: list[tuple[int, int]] = []

    def shift(
        self,
        src: Path,
        dst: Path,
        *,
        semitones: int,
        speed_percent: int = 100,
        cancel: CancelToken,
        log: logging.Logger,
        progress: Callable[[float, str, str], None] | None = None,
    ) -> None:
        del log, progress
        cancel.check()
        self.shifted.append(Path(src).name)
        self.pairs.append((semitones, speed_percent))
        Path(dst).write_bytes(b"shifted")

    def sum_stems(
        self,
        srcs: Sequence[Path],
        dst: Path,
        *,
        cancel: CancelToken,
        log: logging.Logger,
    ) -> None:
        del log
        cancel.check()
        self.sums.append([Path(path).name for path in srcs])
        Path(dst).write_bytes(b"summed")

    def peak_dbfs(self, path: Path, *, cancel: CancelToken, log: logging.Logger) -> float:
        del path, log
        cancel.check()
        return -3.0


class _RenderMedia:
    """The probe, measurement, and preview seams a Render Job needs, without FFmpeg."""

    def probe(self, path: Path) -> MediaInfo:
        del path
        return MediaInfo("pcm_f32le", 44_100, 2, 60.0, "wav", {})

    def measure_waveform(
        self, path: Path, *, cancel: CancelToken, log: logging.Logger
    ) -> WaveformMeasurement:
        del path, log
        cancel.check()
        return WaveformMeasurement(
            peak_dbfs=-3.0,
            duration_s=60.0,
            peaks=(0.5,) * WAVEFORM_BUCKET_COUNT,
        )

    def encode_preview(self, src: Path, dst: Path, **kwargs: object) -> None:
        del src, kwargs
        Path(dst).write_bytes(b"preview")


class _FailingOncePitch(_RecordingPitch):
    """Fails the first Render so a retry must submit the same pair again."""

    def __init__(self) -> None:
        super().__init__()
        self.fail = True

    def shift(
        self,
        src: Path,
        dst: Path,
        *,
        semitones: int,
        speed_percent: int = 100,
        cancel: CancelToken,
        log: logging.Logger,
        progress: Callable[[float, str, str], None] | None = None,
    ) -> None:
        if self.fail:
            self.fail = False
            raise RuntimeError("the render engine failed once")
        super().shift(
            src,
            dst,
            semitones=semitones,
            speed_percent=speed_percent,
            cancel=cancel,
            log=log,
            progress=progress,
        )


class _FakeMedia:
    """Only used as an injected placeholder; no Job runs in these tests."""


@pytest.mark.unit
def test_render_pitch_submits_one_render_job_with_the_requested_scope(
    tmp_path: Path,
) -> None:
    service, store = _service(
        tmp_path, engines=ServiceEngines(pitch=_FakePitch(), media=_FakeMedia())
    )
    _commit_source(store)
    _commit_separation(store)

    job_id = service.render_pitch(_track(), 3, RenderScope.STEMS)

    jobs = service.runner.jobs()
    assert [job.job_id for job in jobs] == [job_id]
    assert jobs[0].kind.value == "render_pitch"
    assert jobs[0].state.value == "queued"
    assert jobs[0].title == "Song"


@pytest.mark.unit
def test_render_pitch_queues_one_job_per_pair_and_reuses_an_active_pair(
    tmp_path: Path,
) -> None:
    service, store = _service(
        tmp_path, engines=ServiceEngines(pitch=_FakePitch(), media=_FakeMedia())
    )
    _commit_source(store)

    first = service.render_pitch(_track(), 0, RenderScope.ORIGINAL, speed_percent=90)
    same = service.render_pitch(_track(), 0, RenderScope.ORIGINAL, speed_percent=90)
    other = service.render_pitch(_track(), 0, RenderScope.ORIGINAL, speed_percent=95)

    assert same == first
    assert other != first
    assert {job.job_id for job in service.runner.jobs()} == {first, other}


@pytest.mark.unit
def test_a_retry_resubmits_the_failed_pair(tmp_path: Path) -> None:
    pitch = _FailingOncePitch()
    service, store = _service(
        tmp_path,
        engines=ServiceEngines(pitch=pitch, media=_RenderMedia()),  # type: ignore[arg-type]
    )
    _commit_source(store)
    track = _track()
    service.runner.start()
    try:
        failed_id = service.render_pitch(track, 0, RenderScope.ORIGINAL, speed_percent=90)
        assert service.runner.wait_idle(timeout=10) is True
        assert service.runner.snapshot(failed_id).state.value == "failed"
        assert service.pitch_sets(track) == ()

        retried_id = service.render_pitch(track, 0, RenderScope.ORIGINAL, speed_percent=90)
        assert service.runner.wait_idle(timeout=10) is True
    finally:
        service.runner.stop(timeout=10)

    assert retried_id != failed_id
    assert service.runner.snapshot(retried_id).state.value == "succeeded"
    (rendered,) = service.pitch_sets(track)
    assert rendered.semitones == 0
    assert rendered.speed_percent == 90


@pytest.mark.unit
def test_a_zero_semitone_speed_render_runs_through_the_application_facade(
    tmp_path: Path,
) -> None:
    pitch = _RecordingPitch()
    workspace = Workspace()
    service, store = _service(
        tmp_path,
        engines=ServiceEngines(pitch=pitch, media=_RenderMedia()),  # type: ignore[arg-type]
        workspace=workspace,
    )
    _commit_source(store)
    track = _track()
    workspace.add_track(track)
    service.runner.start()
    try:
        job_id = service.render_pitch(track, 0, RenderScope.ORIGINAL, speed_percent=90)
        assert service.runner.wait_idle(timeout=10) is True
    finally:
        service.runner.stop(timeout=10)

    snapshot = service.runner.snapshot(job_id)
    assert snapshot.state.value == "succeeded"
    assert snapshot.result_keys["speed_percent"] == "90"
    assert float(snapshot.result_keys["duration_s"]) == pytest.approx(60.0 * 100 / 90)
    assert pitch.pairs == [(0, 90)]

    (rendered,) = service.pitch_sets(track)
    assert rendered.semitones == 0
    assert rendered.speed_percent == 90
    assert rendered.duration_s == pytest.approx(60.0 * 100 / 90)
    assert formatting.label_text(rendered.label) == "90%"

    manifest = store.find_render(rendered.render_key).manifest
    assert manifest["speed_percent"] == 90
    assert manifest["duration_s"] == pytest.approx(60.0 * 100 / 90)

    found = service.pitch_set(track, 0, RenderScope.ORIGINAL, speed_percent=90)
    assert found is not None
    assert found.render_key == rendered.render_key
    assert service.pitch_set(track, 0, RenderScope.ORIGINAL) is None

    preview = service.pitch_preview_target(track, rendered.render_key)
    assert preview is not None
    assert preview.url == f"/media/renders/{rendered.render_key}/original.mp3"
    assert service.preview_available(track.track_id, rendered.render_key) is True

    target = next(
        item
        for item in service.export_targets(track)
        if item.key == f"render:{rendered.render_key}:original"
    )
    assert target.speed_percent == 90
    assert target.duration_s == pytest.approx(60.0 * 100 / 90)
    assert target.base_name == "Song 90pct"

    service.runner.start()
    try:
        cached_id = service.render_pitch(track, 0, RenderScope.ORIGINAL, speed_percent=90)
        assert service.runner.wait_idle(timeout=10) is True
        other_id = service.render_pitch(track, 0, RenderScope.ORIGINAL, speed_percent=95)
        assert service.runner.wait_idle(timeout=10) is True
    finally:
        service.runner.stop(timeout=10)

    assert service.runner.snapshot(cached_id).result_keys["render_key"] == rendered.render_key
    assert pitch.pairs == [(0, 90), (0, 95)]
    assert [item.speed_percent for item in service.pitch_sets(track)] == [90, 95]
    assert service.runner.snapshot(other_id).result_keys["render_key"] != rendered.render_key


@pytest.mark.unit
def test_a_six_stem_render_shifts_six_and_sums_the_five_non_vocal_stems(
    tmp_path: Path,
) -> None:
    pitch = _RecordingPitch()
    service, store = _service(
        tmp_path,
        engines=ServiceEngines(pitch=pitch, media=_RenderMedia()),  # type: ignore[arg-type]
    )
    six_stems = ("vocals", "drums", "bass", "other", "guitar", "piano")
    hashes = _commit_separation(store, stems=six_stems)
    track = _track()
    service.runner.start()
    try:
        job_id = service.render_pitch(track, 3, RenderScope.STEMS)
        assert service.runner.wait_idle(timeout=10) is True
    finally:
        service.runner.stop(timeout=10)

    assert service.runner.snapshot(job_id).state.value == "succeeded"
    assert pitch.shifted == [f"{role}.wav" for role in six_stems]
    assert pitch.sums == [["drums.wav", "bass.wav", "guitar.wav", "piano.wav", "other.wav"]]

    (rendered,) = service.pitch_sets(track)
    assert rendered.scope is RenderScope.STEMS
    artifact = store.find_render(rendered.render_key)
    assert artifact is not None
    assert artifact.stem_roles == six_stems
    inputs = artifact.manifest["inputs"]
    assert isinstance(inputs, list)
    assert [entry["role"] for entry in inputs] == list(six_stems)
    masters = [
        entry.role
        for entry in artifact.files
        if entry.role is not None and not entry.role.endswith(("_preview", "_waveform"))
    ]
    assert masters == [
        "vocals",
        "drums",
        "bass",
        "other",
        "guitar",
        "piano",
        "instrumental",
    ]
    assert sorted(hashes) == sorted(six_stems)


@pytest.mark.unit
def test_render_pitch_rejects_zero_and_stems_without_a_separation_before_submitting(
    tmp_path: Path,
) -> None:
    service, store = _service(
        tmp_path, engines=ServiceEngines(pitch=_FakePitch(), media=_FakeMedia())
    )
    _commit_source(store)

    with pytest.raises(ValueError, match="0 semitones"):
        service.render_pitch(_track(), 0, RenderScope.ORIGINAL)
    with pytest.raises(ValueError, match="stems are not available"):
        service.render_pitch(_track(), 3, RenderScope.STEMS)

    assert service.runner.jobs() == []


@pytest.mark.unit
def test_render_pitch_requires_a_configured_engine(tmp_path: Path) -> None:
    service, store = _service(tmp_path)
    _commit_source(store)

    with pytest.raises(StemForgeError, match="not configured") as raised:
        service.render_pitch(_track(), 3, RenderScope.ORIGINAL)

    assert raised.value.code == "internal.unexpected"
    assert service.runner.jobs() == []


class _BlockingPitch:
    """A Render that stays in ``shift`` until the Track removal cancels it."""

    version = "4.0.0"
    started = __import__("threading").Event()

    def shift(self, src, dst, *, semitones, speed_percent=100, cancel, log, progress=None):  # type: ignore[no-untyped-def]
        del src, dst, semitones, speed_percent, log, progress
        self.started.set()
        while True:
            cancel.check()
            __import__("time").sleep(0.005)

    def sum_stems(self, srcs, dst, *, cancel, log):  # type: ignore[no-untyped-def]
        raise AssertionError("not reached")

    def peak_dbfs(self, path, *, cancel, log):  # type: ignore[no-untyped-def]
        raise AssertionError("not reached")


class _ProbeMedia:
    def probe(self, path: Path) -> MediaInfo:
        del path
        return MediaInfo("pcm_f32le", 44_100, 2, 1.0, "wav", {})


@pytest.mark.unit
def test_removing_the_track_cancels_its_active_job_before_deleting_the_cache(
    tmp_path: Path,
) -> None:
    pitch = _BlockingPitch()
    workspace = Workspace()
    service, store = _service(
        tmp_path,
        engines=ServiceEngines(pitch=pitch, media=_ProbeMedia()),  # type: ignore[arg-type]
        workspace=workspace,
    )
    _commit_source(store)
    track = _track()
    workspace.add_track(track)
    service.runner.start()
    try:
        job_id = service.render_pitch(track, 3, RenderScope.ORIGINAL)
        assert pitch.started.wait(5)

        outcome = service.remove_track(track.track_id)

        assert outcome.track.track_id == track.track_id
        assert service.runner.snapshot(job_id).state.value == "cancelled"
        assert service.snapshot().tracks == ()
        assert not (store.sources_dir / SOURCE_ID).exists()
    finally:
        service.runner.stop(timeout=5)
