"""The Pitch Job's manifest, pair lookup, and disk-space gate."""

from __future__ import annotations

import hashlib
import json
import logging
from collections import namedtuple
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest

from stemforge import errors
from stemforge.artifacts import ArtifactStore
from stemforge.domain.cancellation import CancelToken
from stemforge.domain.models import JobKind, RenderScope
from stemforge.domain.waveform import (
    WAVEFORM_BUCKET_COUNT,
    parse_waveform_document,
    waveform_role,
)
from stemforge.engines.media import MediaInfo, WaveformMeasurement
from stemforge.errors import StemForgeError
from stemforge.jobs.job import JobContext
from stemforge.pipeline.pitch_job import find_pitch_render, run_pitch_job
from stemforge.platform.paths import AppPaths

pytestmark = pytest.mark.unit

SOURCE_ID = "pitch-disk-source"
LOG = logging.getLogger("test.pitch-disk")


def _context() -> JobContext:
    return JobContext(
        job_id="pitch-disk-job",
        kind=JobKind.RENDER_PITCH,
        cancel=CancelToken(),
        log=LOG,
        update=lambda *args, **kwargs: None,
    )


def _store(tmp_path: Path) -> ArtifactStore:
    paths = AppPaths.for_home(tmp_path / "home").ensure()
    store = ArtifactStore(paths)
    staging = store.stage("source-job")
    data = b"canonical-audio"
    (staging / "canonical.wav").write_bytes(data)
    store.commit_source(
        staging,
        SOURCE_ID,
        {
            "schema_version": 1,
            "kind": "source",
            "source_id": SOURCE_ID,
            "files": [
                {
                    "path": "canonical.wav",
                    "role": "canonical",
                    "size": len(data),
                    "sha256": hashlib.sha256(data).hexdigest(),
                }
            ],
        },
    )
    return store


class _Media:
    def probe(self, path: Path) -> MediaInfo:
        del path
        return MediaInfo("pcm_f32le", 44_100, 2, 60.0, "wav", {})

    def encode_preview(self, *args: object, **kwargs: object) -> None:
        raise AssertionError("a render must not encode after a disk check fails")


class _Pitch:
    version = "4.0.0"

    def shift(self, *args: object, **kwargs: object) -> None:
        raise AssertionError("a render must not shift after a disk check fails")

    def sum_stems(self, *args: object, **kwargs: object) -> None:
        raise AssertionError("not reached")

    def peak_dbfs(self, *args: object, **kwargs: object) -> float:
        raise AssertionError("not reached")


@pytest.mark.unit
def test_a_full_cache_volume_fails_before_any_render_is_staged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _store(tmp_path)
    Usage = namedtuple("Usage", "total used free")
    monkeypatch.setattr("shutil.disk_usage", lambda path: Usage(10**12, 0, 100 * 1024**2))

    with pytest.raises(StemForgeError) as caught:
        run_pitch_job(
            _context(),
            artifacts=store,
            pitch=_Pitch(),  # type: ignore[arg-type]
            media=_Media(),  # type: ignore[arg-type]
            source_id=SOURCE_ID,
            semitones=3,
            scope=RenderScope.ORIGINAL,
        )

    assert caught.value.code == errors.STORAGE_DISK_FULL
    assert list(store.iter_renders()) == []
    assert list(store.staging_dir.iterdir()) == []
    assert store.find_source(SOURCE_ID) is not None


class _LongMedia(_Media):
    """Probes an hour of canonical audio so the estimate crosses the floor."""

    def probe(self, path: Path) -> MediaInfo:
        del path
        return MediaInfo("pcm_f32le", 44_100, 2, 3600.0, "wav", {})


@pytest.mark.unit
def test_a_speed_render_reserves_space_for_the_rendered_duration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _store(tmp_path)
    Usage = namedtuple("Usage", "total used free")
    # An hour at 100% needs 2.45 GB and fits; the 90% render's 4000 s needs
    # 2.72 GB, so reserving only the input duration would let the render start.
    monkeypatch.setattr("shutil.disk_usage", lambda path: Usage(10**12, 0, 2_500_000_000))

    with pytest.raises(StemForgeError) as caught:
        run_pitch_job(
            _context(),
            artifacts=store,
            pitch=_Pitch(),  # type: ignore[arg-type]
            media=_LongMedia(),  # type: ignore[arg-type]
            source_id=SOURCE_ID,
            semitones=3,
            speed_percent=90,
            scope=RenderScope.ORIGINAL,
        )

    assert caught.value.code == errors.STORAGE_DISK_FULL
    assert list(store.iter_renders()) == []


class _ShiftPitch:
    """A Render engine that records the pair and writes a stand-in output."""

    version = "4.0.0-test"

    def __init__(self) -> None:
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
        del src, log, progress
        cancel.check()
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
        raise AssertionError("not reached")

    def peak_dbfs(self, path: Path, *, cancel: CancelToken, log: logging.Logger) -> float:
        del path, log
        cancel.check()
        return -3.0


class _RenderMedia:
    """The probe, measurement, and preview seams a Render Job needs, without FFmpeg."""

    def __init__(self, *, peak_dbfs: float = -3.0, fail_waveform: bool = False) -> None:
        self.peak_dbfs = peak_dbfs
        self.fail_waveform = fail_waveform

    def probe(self, path: Path) -> MediaInfo:
        del path
        return MediaInfo("pcm_f32le", 44_100, 2, 60.0, "wav", {})

    def measure_waveform(
        self, path: Path, *, cancel: CancelToken, log: logging.Logger
    ) -> WaveformMeasurement:
        del log
        cancel.check()
        if self.fail_waveform:
            raise StemForgeError(errors.MEDIA_PROBE_FAILED, "waveform measurement failed")
        return WaveformMeasurement(
            peak_dbfs=self.peak_dbfs,
            duration_s=60.0,
            peaks=(0.5,) * WAVEFORM_BUCKET_COUNT,
        )

    def encode_preview(self, src: Path, dst: Path, **kwargs: object) -> None:
        del src, kwargs
        Path(dst).write_bytes(b"preview")


class _StemsPitch(_ShiftPitch):
    """A Render engine that also writes the summed Instrumental."""

    def sum_stems(
        self,
        srcs: Sequence[Path],
        dst: Path,
        *,
        cancel: CancelToken,
        log: logging.Logger,
    ) -> None:
        del srcs, log
        cancel.check()
        Path(dst).write_bytes(b"instrumental")


def _commit_stems(
    store: ArtifactStore, roles: Sequence[str] = ("vocals", "drums", "bass", "other")
) -> None:
    staging = store.stage("job-stems")
    files = []
    for role in roles:
        data = f"{role}-stem".encode()
        (staging / f"{role}.wav").write_bytes(data)
        files.append(
            {
                "path": f"{role}.wav",
                "role": role,
                "size": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
            }
        )
    store.commit_separation(
        staging,
        SOURCE_ID,
        {
            "schema_version": 1,
            "kind": "separation",
            "source_id": SOURCE_ID,
            "stems": list(roles),
            "files": files,
        },
    )


def _sidecar(artifact, role: str) -> dict[str, object]:
    path = artifact.path_for(waveform_role(role))
    assert path is not None, f"manifest has no {role} waveform"
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.unit
def test_a_master_render_commits_the_original_waveform(tmp_path: Path) -> None:
    store = _store(tmp_path)

    rendered = run_pitch_job(
        _context(),
        artifacts=store,
        pitch=_ShiftPitch(),  # type: ignore[arg-type]
        media=_RenderMedia(peak_dbfs=3.0),  # type: ignore[arg-type]
        source_id=SOURCE_ID,
        semitones=3,
        scope=RenderScope.ORIGINAL,
    )

    document = _sidecar(rendered.artifact, "original")
    waveform = parse_waveform_document(document)
    assert waveform is not None
    assert waveform.duration_s == 60.0
    assert set(waveform.peaks) == {0.5}
    assert sorted(rendered.masters) == ["original"]
    assert rendered.artifact.gain_db == -4.0


@pytest.mark.unit
def test_a_stems_render_commits_a_waveform_for_every_output_including_instrumental(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    _commit_stems(store)

    rendered = run_pitch_job(
        _context(),
        artifacts=store,
        pitch=_StemsPitch(),  # type: ignore[arg-type]
        media=_RenderMedia(),  # type: ignore[arg-type]
        source_id=SOURCE_ID,
        semitones=3,
        scope=RenderScope.STEMS,
    )

    roles = ["bass", "drums", "instrumental", "other", "vocals"]
    assert sorted(rendered.masters) == roles
    for role in roles:
        assert parse_waveform_document(_sidecar(rendered.artifact, role)) is not None


@pytest.mark.unit
def test_a_waveform_write_failure_leaves_no_committed_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _store(tmp_path)

    def fail_write(*args: object, **kwargs: object) -> None:
        del args, kwargs
        raise StemForgeError(errors.STORAGE_PERMISSION_DENIED, "waveform write failed")

    monkeypatch.setattr("stemforge.pipeline.pitch_job.write_waveform_sidecar", fail_write)

    with pytest.raises(StemForgeError):
        run_pitch_job(
            _context(),
            artifacts=store,
            pitch=_ShiftPitch(),  # type: ignore[arg-type]
            media=_RenderMedia(),  # type: ignore[arg-type]
            source_id=SOURCE_ID,
            semitones=3,
            scope=RenderScope.ORIGINAL,
        )

    assert list(store.iter_renders()) == []
    assert list(store.staging_dir.iterdir()) == []


@pytest.mark.unit
def test_a_waveform_measurement_failure_leaves_no_committed_set(tmp_path: Path) -> None:
    store = _store(tmp_path)

    with pytest.raises(StemForgeError):
        run_pitch_job(
            _context(),
            artifacts=store,
            pitch=_ShiftPitch(),  # type: ignore[arg-type]
            media=_RenderMedia(fail_waveform=True),  # type: ignore[arg-type]
            source_id=SOURCE_ID,
            semitones=3,
            scope=RenderScope.ORIGINAL,
        )

    assert list(store.iter_renders()) == []
    assert list(store.staging_dir.iterdir()) == []


@pytest.mark.unit
def test_a_speed_render_records_the_pair_and_the_rendered_duration(tmp_path: Path) -> None:
    store = _store(tmp_path)
    pitch = _ShiftPitch()

    rendered = run_pitch_job(
        _context(),
        artifacts=store,
        pitch=pitch,  # type: ignore[arg-type]
        media=_RenderMedia(),  # type: ignore[arg-type]
        source_id=SOURCE_ID,
        semitones=0,
        speed_percent=90,
        scope=RenderScope.ORIGINAL,
    )

    assert pitch.pairs == [(0, 90)]
    assert rendered.semitones == 0
    assert rendered.speed_percent == 90
    assert rendered.duration_s == pytest.approx(60.0 * 100 / 90)
    manifest = rendered.artifact.manifest
    assert manifest["schema_version"] == 2
    assert manifest["speed_percent"] == 90
    assert manifest["duration_s"] == pytest.approx(60.0 * 100 / 90)

    found = find_pitch_render(
        store,
        source_id=SOURCE_ID,
        semitones=0,
        speed_percent=90,
        scope=RenderScope.ORIGINAL,
    )
    assert found is not None
    assert found.artifact.render_key == rendered.artifact.render_key
    assert found.speed_percent == 90
    assert found.duration_s == pytest.approx(60.0 * 100 / 90)
    assert (
        find_pitch_render(
            store,
            source_id=SOURCE_ID,
            semitones=0,
            speed_percent=100,
            scope=RenderScope.ORIGINAL,
        )
        is None
    )


@pytest.mark.unit
def test_a_version_one_render_reads_as_neutral_speed_without_a_duration(tmp_path: Path) -> None:
    store = _store(tmp_path)
    key = "render-v1"
    staging = store.stage("job-v1")
    path = staging / "original.wav"
    path.write_bytes(b"legacy")
    data = path.read_bytes()
    manifest = {
        "schema_version": 1,
        "kind": "render",
        "source_id": SOURCE_ID,
        "render_key": key,
        "scope": "original",
        "semitones": 3,
        "gain_db": 0.0,
        "files": [
            {
                "path": "original.wav",
                "role": "original",
                "size": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
            }
        ],
    }
    store.commit_render(staging, key, manifest)

    found = find_pitch_render(
        store,
        source_id=SOURCE_ID,
        semitones=3,
        scope=RenderScope.ORIGINAL,
    )

    assert found is not None
    assert found.speed_percent == 100
    assert found.duration_s is None
