"""Integration: the Mixdown Job through real FFmpeg and real manifests.

Audio and cover fixtures are generated at test time; no binary media is
committed. Every cache write stays under a ``STEMFORGE_HOME`` in ``tmp_path``;
destination writes stay in the test's own directories.
"""

from __future__ import annotations

import errno
import hashlib
import logging
import math
import shutil
import struct
import subprocess
from pathlib import Path

import pytest

from stemforge import errors
from stemforge.application import MixerState, ServiceEngines, WorkspaceService
from stemforge.artifacts import ArtifactStore
from stemforge.domain.cancellation import CancelToken
from stemforge.domain.export_template import DEFAULT_EXPORT_FILENAME_TEMPLATE
from stemforge.domain.models import (
    JobKind,
    JobState,
    OriginKind,
    Source,
    SourceMetadata,
    Track,
)
from stemforge.domain.section import Section
from stemforge.domain.workspace import Workspace
from stemforge.engines.media import ExportFormat, FfmpegTool, MixFormat
from stemforge.errors import JobCancelled, StemForgeError
from stemforge.jobs.job import JobContext
from stemforge.jobs.runner import JobRunner
from stemforge.pipeline import export_job, mix_source
from stemforge.pipeline.mixdown_job import (
    MixdownChannel,
    MixdownSnapshot,
    run_mixdown_job,
)
from stemforge.platform import binaries
from stemforge.platform.paths import AppPaths
from stemforge.settings import SettingsStore

pytestmark = pytest.mark.integration

LOG = logging.getLogger("test.mixdown-job")
SOURCE_ID = "src-mixdown"
TITLE = "Mixdown Fixture"
DURATION_S = 2.0
STEMS = ("vocals", "drums", "bass", "other")
STEM_EXPRESSION = {
    "vocals": "0.2*sin(2*PI*440*t)",
    "drums": "0.25*sin(2*PI*550*t)",
    "bass": "0.1*sin(2*PI*660*t)",
    "other": "0.05*sin(2*PI*770*t)",
}
MASTER_EXPRESSION = "+".join(STEM_EXPRESSION[role] for role in STEMS)
TAGS = {
    "title": TITLE,
    "artist": "Fixture Artist",
    "album": "Fixture Album",
    "album_artist": "Fixture Album Artist",
    "track": "3",
    "disc": "1",
    "date": "2026",
    "genre": "Test",
    "comment": "Fixture comment",
    "composer": "Fixture Composer",
    "copyright": "Fixture Copyright",
}
SECTION = Section(11_025, 55_125)


# ---------------------------------------------------------------------------
# Fixtures and manifest helpers
# ---------------------------------------------------------------------------


@pytest.fixture(scope="session")
def ffmpeg_path() -> Path:
    try:
        return binaries.ffmpeg()
    except FileNotFoundError as error:  # pragma: no cover - layer prerequisite
        pytest.fail(f"ffmpeg is required for this layer and was not found: {error}")


@pytest.fixture(scope="session")
def ffprobe_path(ffmpeg_path: Path) -> Path:
    try:
        return binaries.ffprobe()
    except FileNotFoundError as error:  # pragma: no cover - layer prerequisite
        pytest.fail(f"ffprobe is required for this layer and was not found: {error}")


@pytest.fixture(scope="session")
def media(ffmpeg_path: Path, ffprobe_path: Path) -> FfmpegTool:
    return FfmpegTool(ffmpeg_path=ffmpeg_path, ffprobe_path=ffprobe_path)


@pytest.fixture(scope="session")
def cover_png(ffmpeg_path: Path, tmp_path_factory: pytest.TempPathFactory) -> Path:
    target = tmp_path_factory.mktemp("mixdown-cover") / "cover.png"
    _run(
        ffmpeg_path,
        "-v",
        "error",
        "-y",
        "-f",
        "lavfi",
        "-i",
        "color=c=blue:s=64x64:d=1",
        "-frames:v",
        "1",
        target,
    )
    return target


def _run(executable: Path, *arguments: object) -> None:
    result = subprocess.run(
        [str(executable), *(str(argument) for argument in arguments)],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def _make_tone(ffmpeg_path: Path, target: Path, expression: str) -> Path:
    _run(
        ffmpeg_path,
        "-v",
        "error",
        "-y",
        "-f",
        "lavfi",
        "-i",
        f"aevalsrc={expression}|{expression}:s=44100:d={DURATION_S}:c=stereo",
        "-c:a",
        "pcm_f32le",
        target,
    )
    return target


def _entry(path: Path, role: str) -> dict[str, object]:
    data = path.read_bytes()
    return {
        "path": path.name,
        "role": role,
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }


def _store(tmp_path: Path) -> ArtifactStore:
    return ArtifactStore(AppPaths.for_home(tmp_path / "home").ensure())


def _commit_source(store: ArtifactStore, canonical: Path, *, cover: Path | None = None) -> None:
    staging = store.stage("source-job")
    target = staging / "canonical.wav"
    shutil.copyfile(canonical, target)
    files = [_entry(target, "canonical")]
    if cover is not None:
        cover_target = staging / "cover.png"
        shutil.copyfile(cover, cover_target)
        files.append(_entry(cover_target, "cover"))
    store.commit_source(
        staging,
        SOURCE_ID,
        {
            "schema_version": 1,
            "kind": "source",
            "source_id": SOURCE_ID,
            "created_at": "2026-11-16T09:00:00+00:00",
            "gain_db": 0.0,
            "metadata": {
                **TAGS,
                "duration_s": DURATION_S,
                "sample_rate": 44_100,
                "channels": 2,
            },
            "files": files,
        },
    )


def _commit_separation(
    store: ArtifactStore,
    *,
    gain_db: float = 0.0,
    stems: tuple[Path, ...] = (),
) -> None:
    staging = store.stage("separation-job")
    files = []
    for role, source in zip(STEMS, stems, strict=False):
        target = staging / f"{role}.wav"
        shutil.copyfile(source, target)
        files.append(_entry(target, role))
    store.commit_separation(
        staging,
        SOURCE_ID,
        {
            "schema_version": 1,
            "kind": "separation",
            "source_id": SOURCE_ID,
            "created_at": "2026-11-16T09:05:00+00:00",
            "gain_db": gain_db,
            "stems": list(STEMS),
            "files": files,
        },
    )


def _commit_render(
    store: ArtifactStore,
    *,
    key: str,
    stems: tuple[Path, ...],
    gain_db: float = 0.0,
    semitones: int = 0,
    speed_percent: int = 100,
    duration_s: float | None = None,
) -> str:
    staging = store.stage(f"render-job-{key}")
    files = []
    for role, source in zip(STEMS, stems, strict=False):
        target = staging / f"{role}.wav"
        shutil.copyfile(source, target)
        files.append(_entry(target, role))
    store.commit_render(
        staging,
        key,
        {
            "schema_version": 2,
            "kind": "render",
            "source_id": SOURCE_ID,
            "render_key": key,
            "created_at": "2026-11-16T09:10:00+00:00",
            "scope": "stems",
            "semitones": semitones,
            "speed_percent": speed_percent,
            "duration_s": duration_s,
            "gain_db": gain_db,
            "files": files,
        },
    )
    return key


def _snapshot(
    store: ArtifactStore,
    *,
    version_key: str = "original",
    semitones: int = 0,
    channels: tuple[MixdownChannel, ...] | None = None,
    section: Section | None = None,
) -> MixdownSnapshot:
    resolved = mix_source.resolve_mix_source(
        store,
        source_id=SOURCE_ID,
        version_key=version_key,
        track_duration_s=DURATION_S,
    )
    assert resolved is not None
    return MixdownSnapshot(
        track_id="track-mixdown",
        source_id=SOURCE_ID,
        version_key=version_key,
        title=TITLE,
        semitones=semitones,
        speed_percent=100,
        fingerprint=resolved.fingerprint,
        duration_s=resolved.duration_s,
        channels=channels
        if channels is not None
        else tuple(MixdownChannel(role, 0.0, False, False) for role in resolved.roles),
        section=section,
    )


def _context(
    events: list[tuple[float, str | None, str | None]] | None = None,
    *,
    job_id: str = "job-mixdown",
    cancel: CancelToken | None = None,
) -> JobContext:
    token = cancel or CancelToken()

    def update(progress) -> None:
        if events is not None:
            events.append((progress.fraction, progress.stage_code, progress.detail_code))

    return JobContext(
        job_id=job_id,
        kind=JobKind.EXPORT,
        cancel=token,
        log=LOG,
        update=update,
    )


def _mixdown(
    store: ArtifactStore,
    media: FfmpegTool,
    snapshot: MixdownSnapshot,
    fmt: ExportFormat,
    destination: Path,
    *,
    events: list[tuple[float, str | None, str | None]] | None = None,
    cancel: CancelToken | None = None,
    template: str = DEFAULT_EXPORT_FILENAME_TEMPLATE,
    normalize: bool = False,
):
    return run_mixdown_job(
        _context(events, cancel=cancel),
        artifacts=store,
        media=media,
        snapshot=snapshot,
        fmt=fmt,
        destination_dir=destination,
        template=template,
        normalize=normalize,
    )


def _read_samples(ffmpeg_path: Path, path: Path) -> tuple[float, ...]:
    result = subprocess.run(
        [str(ffmpeg_path), "-v", "error", "-i", str(path), "-f", "f32le", "-"],
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0
    count = len(result.stdout) // 4
    return struct.unpack(f"<{count}f", result.stdout[: count * 4])


def _sum_stems(
    ffmpeg_path: Path, stems: dict[str, Path], roles: tuple[str, ...]
) -> tuple[float, ...]:
    parts = [_read_samples(ffmpeg_path, stems[role]) for role in roles]
    return tuple(sum(values) for values in zip(*parts, strict=True))


def _peak(media: FfmpegTool, path: Path) -> float:
    return media.measure_waveform(path, cancel=CancelToken(), log=LOG).peak_dbfs


def _maximum_error(actual: tuple[float, ...], expected: tuple[float, ...]) -> float:
    return max(abs(left - right) for left, right in zip(actual, expected, strict=False))


def _destination(tmp_path: Path) -> Path:
    destination = tmp_path / "exports"
    destination.mkdir()
    return destination


def _leaves_no_staging_or_partial(store: ArtifactStore, destination: Path) -> None:
    assert not (store.staging_dir / "job-mixdown").exists()
    assert list(store.tmp_dir.glob("mix-*")) == []
    assert not list(destination.glob("*.partial"))


def _leaves_no_trace(store: ArtifactStore, destination: Path) -> None:
    _leaves_no_staging_or_partial(store, destination)
    assert list(destination.iterdir()) == []


# ---------------------------------------------------------------------------
# Neutral, muted, and soloed sums
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("fmt", "suffix"),
    [(ExportFormat.WAV24, ".wav"), (ExportFormat.FLAC24, ".flac")],
)
def test_a_neutral_mixdown_matches_the_original_master(
    tmp_path: Path,
    ffmpeg_path: Path,
    media: FfmpegTool,
    fmt: ExportFormat,
    suffix: str,
) -> None:
    store = _store(tmp_path)
    master = _make_tone(ffmpeg_path, tmp_path / "master.wav", MASTER_EXPRESSION)
    stems = {
        role: _make_tone(ffmpeg_path, tmp_path / f"{role}.wav", expression)
        for role, expression in STEM_EXPRESSION.items()
    }
    _commit_source(store, master)
    _commit_separation(store, stems=tuple(stems[role] for role in STEMS))
    destination = _destination(tmp_path)

    result = _mixdown(store, media, _snapshot(store), fmt, destination)

    assert result.path.name == f"{TITLE} - Mixdown{suffix}"
    output = _read_samples(ffmpeg_path, result.path)
    expected = _read_samples(ffmpeg_path, master)
    assert len(output) == len(expected)
    assert _maximum_error(output, expected) <= 1e-3
    assert result.manifest["target"] == "mixdown:original"
    assert result.manifest["normalization"] == "none"
    _leaves_no_staging_or_partial(store, destination)


def test_a_mixdown_writes_a_custom_template_name(
    tmp_path: Path,
    ffmpeg_path: Path,
    media: FfmpegTool,
) -> None:
    store = _store(tmp_path)
    master = _make_tone(ffmpeg_path, tmp_path / "master.wav", MASTER_EXPRESSION)
    stems = {
        role: _make_tone(ffmpeg_path, tmp_path / f"{role}.wav", expression)
        for role, expression in STEM_EXPRESSION.items()
    }
    _commit_source(store, master)
    _commit_separation(store, stems=tuple(stems[role] for role in STEMS))
    destination = _destination(tmp_path)

    result = _mixdown(
        store,
        media,
        _snapshot(store),
        ExportFormat.FLAC24,
        destination,
        template="{track} ({version}) - {output}",
    )

    assert result.path.name == f"{TITLE} (Original) - Mixdown.flac"
    _leaves_no_staging_or_partial(store, destination)


def test_a_mixdown_retry_keeps_the_submitted_template(
    tmp_path: Path,
    ffmpeg_path: Path,
    media: FfmpegTool,
) -> None:
    store = _store(tmp_path)
    master = _make_tone(ffmpeg_path, tmp_path / "master.wav", MASTER_EXPRESSION)
    stems = {
        role: _make_tone(ffmpeg_path, tmp_path / f"{role}.wav", expression)
        for role, expression in STEM_EXPRESSION.items()
    }
    _commit_source(store, master)
    _commit_separation(store, stems=tuple(stems[role] for role in STEMS))
    paths = store.paths
    runner = JobRunner(paths=paths)
    workspace = Workspace()
    service = WorkspaceService(
        SettingsStore(paths),
        paths=paths,
        artifacts=store,
        runner=runner,
        engines=ServiceEngines(media=media),
        workspace=workspace,
    )
    artifact = store.find_source(SOURCE_ID)
    assert artifact is not None
    source = Source(
        source_id=SOURCE_ID,
        origin=str(master),
        origin_kind=OriginKind.FILE,
        metadata=SourceMetadata(title=TITLE, artist="Fixture Artist", duration_s=DURATION_S),
        canonical_path=artifact.canonical_path,
        created_at=artifact.created_at,
    )
    track = Track(track_id="track-mixdown-retry", source=source, title=TITLE)
    workspace.add_track(track)
    snapshot = service.freeze_mixdown(track, "original", MixerState.neutral(STEMS), None)
    assert snapshot is not None
    destination = _destination(tmp_path)
    first_template = "{version} - {track} - {output}"
    second_template = "{output} - {track}"
    service.set_export_filename_template(first_template)
    frozen = service.export_filename_template()

    runner.start()
    try:
        first_id = service.submit_mixdown(
            track,
            snapshot,
            ExportFormat.WAV24,
            destination,
            template=frozen,
        )
        assert runner.wait_idle(timeout=120) is True
        service.set_export_filename_template(second_template)
        retry_id = service.submit_mixdown(
            track,
            snapshot,
            ExportFormat.WAV24,
            destination,
            template=frozen,
        )
        assert runner.wait_idle(timeout=120) is True
        first_snapshot = runner.snapshot(first_id)
        retry_snapshot = runner.snapshot(retry_id)
    finally:
        runner.stop(timeout=10)

    assert first_snapshot.state is JobState.SUCCEEDED, first_snapshot
    assert retry_snapshot.state is JobState.SUCCEEDED, retry_snapshot
    first = service.export_result(first_id)
    retry = service.export_result(retry_id)
    assert first is not None
    assert retry is not None
    assert first.path.name == f"Original - {TITLE} - Mixdown.wav"
    assert retry.path.name == f"Original - {TITLE} - Mixdown (2).wav"
    assert service.export_filename_template() == second_template
    _leaves_no_staging_or_partial(store, destination)


def test_a_muted_stem_leaves_the_non_vocal_sum(
    tmp_path: Path, ffmpeg_path: Path, media: FfmpegTool
) -> None:
    store = _store(tmp_path)
    master = _make_tone(ffmpeg_path, tmp_path / "master.wav", MASTER_EXPRESSION)
    stems = {
        role: _make_tone(ffmpeg_path, tmp_path / f"{role}.wav", expression)
        for role, expression in STEM_EXPRESSION.items()
    }
    _commit_source(store, master)
    _commit_separation(store, stems=tuple(stems[role] for role in STEMS))
    destination = _destination(tmp_path)
    channels = tuple(MixdownChannel(role, 0.0, role == "vocals", False) for role in STEMS)

    result = _mixdown(
        store,
        media,
        _snapshot(store, channels=channels),
        ExportFormat.WAV24,
        destination,
    )

    output = _read_samples(ffmpeg_path, result.path)
    expected = _sum_stems(ffmpeg_path, stems, ("drums", "bass", "other"))
    assert _maximum_error(output, expected) <= 1e-3
    assert result.manifest["mixdown"]["channels"][0]["muted"] is True


def test_a_soloed_stem_leaves_only_that_stem(
    tmp_path: Path, ffmpeg_path: Path, media: FfmpegTool
) -> None:
    store = _store(tmp_path)
    master = _make_tone(ffmpeg_path, tmp_path / "master.wav", MASTER_EXPRESSION)
    stems = {
        role: _make_tone(ffmpeg_path, tmp_path / f"{role}.wav", expression)
        for role, expression in STEM_EXPRESSION.items()
    }
    _commit_source(store, master)
    _commit_separation(store, stems=tuple(stems[role] for role in STEMS))
    destination = _destination(tmp_path)
    channels = tuple(MixdownChannel(role, 0.0, False, role == "drums") for role in STEMS)

    result = _mixdown(
        store,
        media,
        _snapshot(store, channels=channels),
        ExportFormat.WAV24,
        destination,
    )

    output = _read_samples(ffmpeg_path, result.path)
    expected = _read_samples(ffmpeg_path, stems["drums"])
    assert _maximum_error(output, expected) <= 1e-3


# ---------------------------------------------------------------------------
# Section
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("fmt", "suffix", "tolerance"),
    [
        (ExportFormat.WAV24, ".wav", 1 / 44_100),
        (ExportFormat.FLAC24, ".flac", 1 / 44_100),
        (ExportFormat.MP3_320, ".mp3", 1_152 / 44_100),
    ],
)
def test_a_section_mixdown_cuts_before_the_set_gain(
    tmp_path: Path,
    ffmpeg_path: Path,
    media: FfmpegTool,
    fmt: ExportFormat,
    suffix: str,
    tolerance: float,
) -> None:
    store = _store(tmp_path)
    master = _make_tone(ffmpeg_path, tmp_path / "master.wav", MASTER_EXPRESSION)
    stems = {
        role: _make_tone(ffmpeg_path, tmp_path / f"{role}.wav", expression)
        for role, expression in STEM_EXPRESSION.items()
    }
    _commit_source(store, master)
    _commit_separation(store, stems=tuple(stems[role] for role in STEMS))
    destination = _destination(tmp_path)

    result = _mixdown(
        store,
        media,
        _snapshot(store, section=SECTION),
        fmt,
        destination,
    )

    assert result.path.name == f"{TITLE} - Mixdown [0m00.250s-0m01.250s]{suffix}"
    assert result.duration_s == pytest.approx(1.0, abs=tolerance)
    assert result.manifest["section"] == {
        "start_sample": SECTION.start_sample,
        "end_sample": SECTION.end_sample,
        "duration_s": pytest.approx(1.0),
    }
    if fmt is not ExportFormat.MP3_320:
        output = _read_samples(ffmpeg_path, result.path)
        source = _read_samples(ffmpeg_path, master)
        expected = source[SECTION.start_sample * 2 : SECTION.end_sample * 2]
        assert len(output) == len(expected)
        assert _maximum_error(output, expected) <= 1e-3


def test_a_section_mixdown_on_a_stems_render_cuts_the_render_version(
    tmp_path: Path,
    ffmpeg_path: Path,
    media: FfmpegTool,
) -> None:
    store = _store(tmp_path)
    master = _make_tone(ffmpeg_path, tmp_path / "master.wav", MASTER_EXPRESSION)
    stems = {
        role: _make_tone(ffmpeg_path, tmp_path / f"{role}.wav", expression)
        for role, expression in STEM_EXPRESSION.items()
    }
    _commit_source(store, master)
    render_key = _commit_render(
        store,
        key="render-mixdown",
        stems=tuple(stems[role] for role in STEMS),
        semitones=3,
        duration_s=DURATION_S,
    )
    destination = _destination(tmp_path)

    result = _mixdown(
        store,
        media,
        _snapshot(store, version_key=render_key, semitones=3, section=SECTION),
        ExportFormat.WAV24,
        destination,
    )

    assert result.path.name == f"{TITLE} - Mixdown +3st [0m00.250s-0m01.250s].wav"
    assert result.duration_s == pytest.approx(1.0, abs=1 / 44_100)
    output = _read_samples(ffmpeg_path, result.path)
    expected = _sum_stems(ffmpeg_path, stems, STEMS)[
        SECTION.start_sample * 2 : SECTION.end_sample * 2
    ]
    assert len(output) == len(expected) == (SECTION.end_sample - SECTION.start_sample) * 2
    assert _maximum_error(output, expected) <= 1e-3
    assert result.manifest["target"] == f"mixdown:{render_key}"
    assert result.manifest["mixdown"]["version"] == render_key
    assert result.manifest["section"] == {
        "start_sample": SECTION.start_sample,
        "end_sample": SECTION.end_sample,
        "duration_s": pytest.approx(1.0),
    }
    _leaves_no_staging_or_partial(store, destination)


@pytest.mark.parametrize(
    ("fmt", "suffix"),
    [
        (ExportFormat.WAV24, ".wav"),
        (ExportFormat.FLAC24, ".flac"),
        (ExportFormat.MP3_320, ".mp3"),
    ],
)
def test_a_section_cuts_a_hot_sum_before_the_gain_so_the_span_never_clamps(
    tmp_path: Path,
    ffmpeg_path: Path,
    media: FfmpegTool,
    fmt: ExportFormat,
    suffix: str,
) -> None:
    store = _store(tmp_path)
    gain_db = 12.0
    master = _make_tone(ffmpeg_path, tmp_path / "master.wav", MASTER_EXPRESSION)
    stems = {
        role: _make_tone(
            ffmpeg_path,
            tmp_path / f"{role}.wav",
            f"0.05*sin(2*PI*{frequency}*t)+0.65*sin(2*PI*{frequency}*t)*gte(t\\,1.5)",
        )
        for role, frequency in (("vocals", 440), ("drums", 550), ("bass", 660), ("other", 770))
    }
    _commit_source(store, master)
    _commit_separation(store, gain_db=gain_db, stems=tuple(stems[role] for role in STEMS))
    destination = _destination(tmp_path)

    result = _mixdown(
        store,
        media,
        _snapshot(store, section=SECTION),
        fmt,
        destination,
    )

    assert result.path.name == f"{TITLE} - Mixdown [0m00.250s-0m01.250s]{suffix}"
    assert result.manifest["gain_db"] == gain_db
    assert result.manifest["normalization"] == "none"
    # The hot region after 1.5 s would clamp once the Presentation gain is applied; the
    # clipped span is outside the Section, so the exported span stays unclipped.
    assert result.manifest["mixdown"]["clipping"] is True
    assert result.manifest["mixdown"]["peak_dbfs"] > 0.0
    expected = _sum_stems(ffmpeg_path, stems, STEMS)[
        SECTION.start_sample * 2 : SECTION.end_sample * 2
    ]
    factor = 10 ** (gain_db / 20)
    expected_peak = max(abs(value) for value in expected) * factor
    assert 0.0 < expected_peak < 0.9
    if fmt is ExportFormat.MP3_320:
        assert result.duration_s == pytest.approx(1.0, abs=1_152 / 44_100)
        peak = max(abs(value) for value in _read_samples(ffmpeg_path, result.path))
        assert peak == pytest.approx(expected_peak, abs=0.1)
        assert peak < 1.0
    else:
        output = _read_samples(ffmpeg_path, result.path)
        assert len(output) == len(expected)
        assert _maximum_error(output, [value * factor for value in expected]) <= 2e-3
        assert max(abs(value) for value in output) == pytest.approx(expected_peak, abs=2e-3)
        assert max(abs(value) for value in output) < 1.0
    assert result.manifest["section"] == {
        "start_sample": SECTION.start_sample,
        "end_sample": SECTION.end_sample,
        "duration_s": pytest.approx(1.0),
    }
    _leaves_no_staging_or_partial(store, destination)


# ---------------------------------------------------------------------------
# Hot sums, tags, and covers
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("fmt", "suffix"),
    [
        (ExportFormat.WAV24, ".wav"),
        (ExportFormat.FLAC24, ".flac"),
        (ExportFormat.MP3_320, ".mp3"),
    ],
)
def test_a_hot_sum_clamps_and_records_the_positive_pre_encode_peak(
    tmp_path: Path,
    ffmpeg_path: Path,
    media: FfmpegTool,
    fmt: ExportFormat,
    suffix: str,
) -> None:
    store = _store(tmp_path)
    master = _make_tone(ffmpeg_path, tmp_path / "master.wav", MASTER_EXPRESSION)
    stems = {
        role: _make_tone(ffmpeg_path, tmp_path / f"{role}.wav", expression)
        for role, expression in STEM_EXPRESSION.items()
    }
    _commit_source(store, master)
    _commit_separation(store, gain_db=6.0, stems=tuple(stems[role] for role in STEMS))
    destination = _destination(tmp_path)

    result = _mixdown(store, media, _snapshot(store), fmt, destination)

    mixdown = result.manifest["mixdown"]
    assert mixdown["peak_dbfs"] > 0.0
    assert mixdown["clipping"] is True
    assert result.manifest["normalization"] == "none"
    # WAV 24 and FLAC 24 store integers and saturate at full scale. MP3 encoders
    # accept a float above 1.0, so a decoded MP3 can sit just above 0 dBFS; the
    # pre-encode peak is the clamp and clipping record either way.
    if fmt is ExportFormat.MP3_320:
        assert _peak(media, result.path) >= -0.05
    else:
        assert _peak(media, result.path) <= 0.05
    assert result.path.name == f"{TITLE} - Mixdown{suffix}"


def test_a_hot_sum_under_a_negative_set_gain_stages_float_wav_and_attenuates(
    tmp_path: Path,
    ffmpeg_path: Path,
    media: FfmpegTool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _store(tmp_path)
    expression = {
        "vocals": "1.26*sin(2*PI*440*t)",
        "drums": "0.02*sin(2*PI*440*t)",
        "bass": "0.02*sin(2*PI*440*t)",
        "other": "0.02*sin(2*PI*440*t)",
    }
    stems = {
        role: _make_tone(ffmpeg_path, tmp_path / f"{role}.wav", text)
        for role, text in expression.items()
    }
    master = _make_tone(ffmpeg_path, tmp_path / "master.wav", "1.32*sin(2*PI*440*t)")
    gain_db = -3.0
    _commit_source(store, master)
    _commit_separation(store, gain_db=gain_db, stems=tuple(stems[role] for role in STEMS))
    destination = _destination(tmp_path)
    staged = []
    real_mix_stems = media.mix_stems

    def record_mix(*args, **kwargs):
        mixed = real_mix_stems(*args, **kwargs)
        staged.append(mixed)
        return mixed

    monkeypatch.setattr(media, "mix_stems", record_mix)

    result = _mixdown(store, media, _snapshot(store), ExportFormat.WAV24, destination)

    assert len(staged) == 1
    assert staged[0].format is MixFormat.WAV
    assert staged[0].path.suffix == ".wav"
    assert staged[0].peak_dbfs == pytest.approx(20 * math.log10(1.32), abs=0.02)
    mixdown = result.manifest["mixdown"]
    assert mixdown["sum_peak_dbfs"] > 0.0
    assert mixdown["peak_dbfs"] == pytest.approx(20 * math.log10(1.32) + gain_db, abs=0.02)
    assert mixdown["peak_dbfs"] < 0.0
    assert mixdown["clipping"] is False
    expected = _sum_stems(ffmpeg_path, stems, STEMS)
    factor = 10 ** (gain_db / 20)
    output = _read_samples(ffmpeg_path, result.path)
    assert _maximum_error(output, [value * factor for value in expected]) <= 1e-6
    assert max(abs(value) for value in output) == pytest.approx(1.32 * factor, abs=1e-6)
    _leaves_no_staging_or_partial(store, destination)


# ---------------------------------------------------------------------------
# Peak normalization
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("fmt", "suffix"),
    [(ExportFormat.WAV24, ".wav"), (ExportFormat.FLAC24, ".flac")],
)
def test_a_hot_mixdown_normalizes_to_the_peak_target(
    tmp_path: Path,
    ffmpeg_path: Path,
    media: FfmpegTool,
    fmt: ExportFormat,
    suffix: str,
) -> None:
    store = _store(tmp_path)
    gain_db = 6.0
    master = _make_tone(ffmpeg_path, tmp_path / "master.wav", MASTER_EXPRESSION)
    stems = {
        role: _make_tone(ffmpeg_path, tmp_path / f"{role}.wav", expression)
        for role, expression in STEM_EXPRESSION.items()
    }
    _commit_source(store, master)
    _commit_separation(store, gain_db=gain_db, stems=tuple(stems[role] for role in STEMS))
    destination = _destination(tmp_path)
    events: list[tuple[float, str | None, str | None]] = []

    result = _mixdown(
        store,
        media,
        _snapshot(store),
        fmt,
        destination,
        events=events,
        normalize=True,
    )

    manifest = result.manifest
    mixdown = manifest["mixdown"]
    assert result.path.name == f"{TITLE} - Mixdown{suffix}"
    assert manifest["gain_db"] == gain_db
    assert manifest["normalization"] == "peak"
    assert manifest["normalization_target_dbfs"] == -1.0
    assert manifest["normalization_peak_dbfs"] == pytest.approx(mixdown["peak_dbfs"])
    assert manifest["normalization_gain_db"] == pytest.approx(-1.0 - mixdown["peak_dbfs"])
    assert manifest["normalization_gain_db"] < 0.0
    assert manifest["applied_gain_db"] == pytest.approx(gain_db + manifest["normalization_gain_db"])
    assert mixdown["clipping"] is True
    assert mixdown["peak_dbfs"] > 0.0
    assert _peak(media, result.path) == pytest.approx(-1.0, abs=0.02)
    assert "job.stage.export.measuring_peak" not in [stage for _, stage, _ in events]
    _leaves_no_staging_or_partial(store, destination)


def test_a_quiet_mixdown_is_lifted_to_the_peak_target(
    tmp_path: Path,
    ffmpeg_path: Path,
    media: FfmpegTool,
) -> None:
    store = _store(tmp_path)
    expression = {
        "vocals": "0.05*sin(2*PI*440*t)",
        "drums": "0.05*sin(2*PI*550*t)",
        "bass": "0.05*sin(2*PI*660*t)",
        "other": "0.05*sin(2*PI*770*t)",
    }
    master = _make_tone(ffmpeg_path, tmp_path / "master.wav", MASTER_EXPRESSION)
    stems = {
        role: _make_tone(ffmpeg_path, tmp_path / f"{role}.wav", text)
        for role, text in expression.items()
    }
    _commit_source(store, master)
    _commit_separation(store, stems=tuple(stems[role] for role in STEMS))
    destination = _destination(tmp_path)
    events: list[tuple[float, str | None, str | None]] = []

    result = _mixdown(
        store,
        media,
        _snapshot(store),
        ExportFormat.FLAC24,
        destination,
        events=events,
        normalize=True,
    )

    manifest = result.manifest
    mixdown = manifest["mixdown"]
    assert manifest["gain_db"] == 0.0
    assert manifest["normalization"] == "peak"
    assert mixdown["peak_dbfs"] < -10.0
    assert mixdown["clipping"] is False
    assert manifest["normalization_peak_dbfs"] == pytest.approx(mixdown["peak_dbfs"])
    assert manifest["normalization_gain_db"] > 0.0
    assert manifest["applied_gain_db"] == pytest.approx(manifest["normalization_gain_db"])
    assert _peak(media, result.path) == pytest.approx(-1.0, abs=0.02)
    assert "job.stage.export.measuring_peak" not in [stage for _, stage, _ in events]
    _leaves_no_staging_or_partial(store, destination)


def test_a_section_mixdown_normalizes_the_section_not_the_whole_sum(
    tmp_path: Path,
    ffmpeg_path: Path,
    media: FfmpegTool,
) -> None:
    store = _store(tmp_path)
    gain_db = 12.0
    master = _make_tone(ffmpeg_path, tmp_path / "master.wav", MASTER_EXPRESSION)
    stems = {
        role: _make_tone(
            ffmpeg_path,
            tmp_path / f"{role}.wav",
            f"0.05*sin(2*PI*{frequency}*t)+0.65*sin(2*PI*{frequency}*t)*gte(t\\,1.5)",
        )
        for role, frequency in (("vocals", 440), ("drums", 550), ("bass", 660), ("other", 770))
    }
    _commit_source(store, master)
    _commit_separation(store, gain_db=gain_db, stems=tuple(stems[role] for role in STEMS))
    destination = _destination(tmp_path)
    events: list[tuple[float, str | None, str | None]] = []

    result = _mixdown(
        store,
        media,
        _snapshot(store, section=SECTION),
        ExportFormat.WAV24,
        destination,
        events=events,
        normalize=True,
    )

    manifest = result.manifest
    mixdown = manifest["mixdown"]
    expected = _sum_stems(ffmpeg_path, stems, STEMS)[
        SECTION.start_sample * 2 : SECTION.end_sample * 2
    ]
    expected_peak = max(abs(value) for value in expected) * 10 ** (gain_db / 20)
    section_peak_dbfs = 20 * math.log10(expected_peak)
    assert 0.0 < expected_peak < 0.9
    assert manifest["gain_db"] == gain_db
    assert manifest["normalization"] == "peak"
    assert manifest["normalization_peak_dbfs"] == pytest.approx(section_peak_dbfs, abs=0.05)
    assert manifest["normalization_gain_db"] == pytest.approx(-1.0 - section_peak_dbfs, abs=0.05)
    assert manifest["applied_gain_db"] == pytest.approx(
        gain_db + manifest["normalization_gain_db"], abs=0.05
    )
    assert mixdown["clipping"] is True
    assert mixdown["peak_dbfs"] > 0.0
    assert mixdown["peak_dbfs"] > manifest["normalization_peak_dbfs"] + 6.0
    assert _peak(media, result.path) == pytest.approx(-1.0, abs=0.02)
    assert "job.stage.export.measuring_peak" in [stage for _, stage, _ in events]
    _leaves_no_staging_or_partial(store, destination)


def test_the_mixdown_keeps_the_sources_tags_and_cover(
    tmp_path: Path,
    ffmpeg_path: Path,
    media: FfmpegTool,
    cover_png: Path,
) -> None:
    store = _store(tmp_path)
    master = _make_tone(ffmpeg_path, tmp_path / "master.wav", MASTER_EXPRESSION)
    stems = {
        role: _make_tone(ffmpeg_path, tmp_path / f"{role}.wav", expression)
        for role, expression in STEM_EXPRESSION.items()
    }
    _commit_source(store, master, cover=cover_png)
    _commit_separation(store, stems=tuple(stems[role] for role in STEMS))
    destination = _destination(tmp_path)

    result = _mixdown(store, media, _snapshot(store), ExportFormat.FLAC24, destination)

    info = media.probe(result.path)
    for key, value in TAGS.items():
        assert info.tags[key] == value, key
    assert result.path.name == f"{TITLE} - Mixdown.flac"


# ---------------------------------------------------------------------------
# Cancel and destination failures
# ---------------------------------------------------------------------------


def test_a_cancelled_mixdown_removes_staging_and_leaves_no_file(
    tmp_path: Path, ffmpeg_path: Path, media: FfmpegTool
) -> None:
    store = _store(tmp_path)
    master = _make_tone(ffmpeg_path, tmp_path / "master.wav", MASTER_EXPRESSION)
    stems = {
        role: _make_tone(ffmpeg_path, tmp_path / f"{role}.wav", expression)
        for role, expression in STEM_EXPRESSION.items()
    }
    _commit_source(store, master)
    _commit_separation(store, stems=tuple(stems[role] for role in STEMS))
    destination = _destination(tmp_path)
    token = CancelToken()

    def update(progress) -> None:
        if progress.stage_code == "job.stage.export.mixing" and progress.fraction >= 0.45:
            token.cancel()

    context = JobContext(
        job_id="job-mixdown",
        kind=JobKind.EXPORT,
        cancel=token,
        log=LOG,
        update=update,
    )

    with pytest.raises(JobCancelled):
        run_mixdown_job(
            context,
            artifacts=store,
            media=media,
            snapshot=_snapshot(store),
            fmt=ExportFormat.WAV24,
            destination_dir=destination,
        )

    _leaves_no_trace(store, destination)


def test_a_destination_failure_removes_staging_and_the_partial(
    tmp_path: Path,
    ffmpeg_path: Path,
    media: FfmpegTool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _store(tmp_path)
    master = _make_tone(ffmpeg_path, tmp_path / "master.wav", MASTER_EXPRESSION)
    stems = {
        role: _make_tone(ffmpeg_path, tmp_path / f"{role}.wav", expression)
        for role, expression in STEM_EXPRESSION.items()
    }
    _commit_source(store, master)
    _commit_separation(store, stems=tuple(stems[role] for role in STEMS))
    destination = _destination(tmp_path)

    def fail_commit(partial: Path, **kwargs: object) -> Path:
        raise OSError(errno.EIO, "injected rename failure")

    monkeypatch.setattr(export_job, "_commit_without_overwrite", fail_commit)

    with pytest.raises(StemForgeError) as raised:
        _mixdown(store, media, _snapshot(store), ExportFormat.WAV24, destination)

    assert raised.value.code == errors.EXPORT_WRITE_FAILED
    _leaves_no_trace(store, destination)
