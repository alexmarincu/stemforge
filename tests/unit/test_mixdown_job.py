"""The Mixdown Job and its frozen snapshot: two-stage render and cleanup."""

from __future__ import annotations

import hashlib
import itertools
import logging
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from stemforge import errors
from stemforge.artifacts import ArtifactStore
from stemforge.domain.cancellation import CancelToken
from stemforge.domain.models import JobKind
from stemforge.domain.section import Section
from stemforge.engines.media import (
    CanonicalMetadata,
    ExportFormat,
    MediaInfo,
    MixFormat,
    MixResult,
    StemMixInput,
)
from stemforge.errors import JobCancelled, StemForgeError
from stemforge.jobs.job import JobContext
from stemforge.pipeline import mix_source
from stemforge.pipeline.export_names import (
    MAX_BASE_CHARS,
    MAX_FILENAME_BYTES,
    section_suffix,
)
from stemforge.pipeline.mixdown_job import (
    MixdownChannel,
    MixdownSnapshot,
    run_mixdown_job,
)
from stemforge.platform.paths import AppPaths

pytestmark = pytest.mark.unit

LOG = logging.getLogger("test.mixdown-job")
SOURCE_ID = "src-mixdown"
TITLE = "Song"
ROLES = ("vocals", "drums", "bass", "other")
STAGING_GAIN_DB = -2.0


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


def _commit_source(store: ArtifactStore) -> None:
    staging = store.stage("source-job")
    canonical = staging / "canonical.wav"
    canonical.write_bytes(b"fake canonical audio")
    store.commit_source(
        staging,
        SOURCE_ID,
        {
            "schema_version": 1,
            "kind": "source",
            "source_id": SOURCE_ID,
            "created_at": datetime(2026, 11, 16, 9, 0, tzinfo=UTC).isoformat(),
            "gain_db": 0.0,
            "metadata": {
                "title": TITLE,
                "artist": "Artist",
                "album": "Album",
                "track": "1",
                "date": "2026",
                "duration_s": 120.0,
                "sample_rate": 44_100,
                "channels": 2,
            },
            "files": [_entry(canonical, "canonical")],
        },
    )


def _commit_separation(
    store: ArtifactStore,
    *,
    gain_db: float = STAGING_GAIN_DB,
    roles: tuple[str, ...] = ROLES,
) -> None:
    staging = store.stage("separation-job")
    files = []
    for role in (*roles, "instrumental"):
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
            "stems": list(roles),
            "files": files,
        },
    )


def _resolved(store: ArtifactStore, version_key: str = "original"):
    resolved = mix_source.resolve_mix_source(
        store,
        source_id=SOURCE_ID,
        version_key=version_key,
        track_duration_s=120.0,
    )
    assert resolved is not None
    return resolved


def _snapshot(
    store: ArtifactStore,
    *,
    version_key: str = "original",
    semitones: int = 0,
    speed_percent: int = 100,
    section: Section | None = None,
    channels: tuple[MixdownChannel, ...] | None = None,
    fingerprint: str | None = None,
) -> MixdownSnapshot:
    resolved = _resolved(store, version_key)
    return MixdownSnapshot(
        track_id="track-mixdown",
        source_id=SOURCE_ID,
        version_key=version_key,
        title=TITLE,
        semitones=semitones,
        speed_percent=speed_percent,
        fingerprint=resolved.fingerprint if fingerprint is None else fingerprint,
        duration_s=resolved.duration_s,
        channels=channels
        if channels is not None
        else tuple(MixdownChannel(role, 0.0, False, False) for role in resolved.roles),
        section=section,
    )


@dataclass
class _MixCall:
    stems: tuple[StemMixInput, ...]
    dst: Path
    presentation_gain_db: float
    deferred_gain_db: float
    fmt: MixFormat


@dataclass
class _EncodeCall:
    src: Path
    dst: Path
    fmt: ExportFormat
    gain_db: float
    section: Section | None
    metadata: CanonicalMetadata


class _RecordingMedia:
    """A MediaTool double: records both stages and writes real stand-in bytes."""

    def __init__(
        self,
        *,
        peak_dbfs: float = -3.0,
        measured_peak_dbfs: float = -3.0,
    ) -> None:
        self.peak_dbfs = peak_dbfs
        self.measured_peak_dbfs = measured_peak_dbfs
        self.mix_calls: list[_MixCall] = []
        self.encode_calls: list[_EncodeCall] = []
        self.measure_peak_calls: list[tuple[Path, Section | None, float]] = []
        self._tags: dict[Path, dict[str, str]] = {}
        self.cancel_in_encode = False

    def probe(self, path: Path) -> MediaInfo:
        return MediaInfo(
            codec="pcm_f32le",
            sample_rate=44_100,
            channels=2,
            duration_s=120.0,
            format="wav",
            tags=self._tags.get(path, {}),
        )

    def mix_stems(
        self,
        stems,
        dst: Path,
        *,
        presentation_gain_db: float,
        deferred_gain_db: float = 0.0,
        fmt: MixFormat = MixFormat.FLAC,
        cancel: CancelToken,
        log: logging.Logger,
    ) -> MixResult:
        del log
        cancel.check()
        self.mix_calls.append(
            _MixCall(
                stems=tuple(stems),
                dst=dst,
                presentation_gain_db=presentation_gain_db,
                deferred_gain_db=deferred_gain_db,
                fmt=fmt,
            )
        )
        target = dst if dst.suffix.lower() == fmt.suffix else dst.with_suffix(fmt.suffix)
        target.write_bytes(b"mix:" + b"|".join(stem.master.read_bytes() for stem in stems))
        return MixResult(path=target, format=fmt, peak_dbfs=self.peak_dbfs)

    def encode_export(
        self,
        src: Path,
        dst: Path,
        *,
        fmt: ExportFormat,
        metadata: CanonicalMetadata,
        gain_db: float,
        cover: Path | None,
        cancel: CancelToken,
        log: logging.Logger,
        section: Section | None = None,
    ) -> None:
        del cover, log
        if self.cancel_in_encode:
            cancel.cancel()
        cancel.check()
        dst.write_bytes(b"encoded:" + src.read_bytes())
        self._tags[dst] = dict(metadata.tags())
        self.encode_calls.append(
            _EncodeCall(
                src=src,
                dst=dst,
                fmt=fmt,
                gain_db=gain_db,
                section=section,
                metadata=metadata,
            )
        )

    def measure_peak(
        self,
        path: Path,
        *,
        section: Section | None = None,
        gain_db: float = 0.0,
        cancel: CancelToken,
        log: logging.Logger,
    ) -> float:
        del log
        cancel.check()
        self.measure_peak_calls.append((path, section, gain_db))
        return self.measured_peak_dbfs


def _context(
    events: list[tuple[float, str | None, str | None]] | None = None,
    *,
    cancel: CancelToken | None = None,
    job_id: str = "job-mixdown",
) -> JobContext:
    def update(progress) -> None:
        if events is not None:
            events.append((progress.fraction, progress.stage_code, progress.detail_code))

    return JobContext(
        job_id=job_id,
        kind=JobKind.EXPORT,
        cancel=cancel or CancelToken(),
        log=LOG,
        update=update,
    )


def _destination(tmp_path: Path) -> Path:
    destination = tmp_path / "destination"
    destination.mkdir()
    return destination


def _run(
    store: ArtifactStore,
    media: _RecordingMedia,
    snapshot: MixdownSnapshot,
    destination: Path,
    *,
    events: list[tuple[float, str | None, str | None]] | None = None,
    cancel: CancelToken | None = None,
    fmt: ExportFormat = ExportFormat.WAV24,
    normalize: bool = False,
) -> SimpleNamespace:
    return run_mixdown_job(
        _context(events, cancel=cancel),
        artifacts=store,
        media=media,  # type: ignore[arg-type]
        snapshot=snapshot,
        fmt=fmt,
        destination_dir=destination,
        normalize_peak=normalize,
    )


def test_snapshot_names_the_mixdown_for_the_version_and_section(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _commit_source(store)
    _commit_separation(store)
    section = Section(1_995_525, 3_087_000)

    original = _snapshot(store)
    render = _snapshot(store, semitones=3, speed_percent=90)
    sectioned = _snapshot(store, section=section)

    assert original.base_name == f"{TITLE} - Mixdown"
    assert render.base_name == f"{TITLE} - Mixdown +3st 90pct"
    assert sectioned.base_name == f"{TITLE} - Mixdown [0m45.250s-1m10.000s]"
    assert original.target_key == "mixdown:original"


def test_a_long_section_mixdown_keeps_the_suffix_and_every_cap(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _commit_source(store)
    _commit_separation(store)
    section = Section(1_995_525, 3_087_000)
    suffix = section_suffix(section.start_sample, section.end_sample)
    snapshot = replace(
        _snapshot(store, semitones=3, speed_percent=90, section=section),
        title="a" * 300,
    )

    base = snapshot.render_base_name()
    name = snapshot.file_name(".mp3")

    assert len(base) == MAX_BASE_CHARS
    assert base.endswith(f" - Mixdown +3st 90pct {suffix}")
    assert len(name.encode("utf-8")) <= MAX_FILENAME_BYTES
    assert name.endswith(f"{suffix}.mp3")


def test_a_mixdown_renders_a_custom_template_and_final_file_name(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _commit_source(store)
    _commit_separation(store)
    section = Section(1_995_525, 3_087_000)
    render = _snapshot(store, semitones=3, speed_percent=90)
    sectioned = _snapshot(store, section=section)

    assert render.render_base_name(template="{track}~{output}~{version}") == (
        "Song~Mixdown~+3st 90pct"
    )
    assert render.render_base_name(template="{track}[ {pitch}][ {speed}]") == ("Song +3st 90pct")
    assert _snapshot(store).render_base_name(template="{version} - {output}") == (
        "Original - Mixdown"
    )
    assert sectioned.render_base_name(template="{track}[ {section}]") == (
        f"Song {section_suffix(section.start_sample, section.end_sample)}"
    )
    assert render.file_name(".flac", template="{track}/{output}") == "Song_Mixdown.flac"
    assert (
        sectioned.file_name(".wav", template="{track}[ {section}]")
        == f"Song {section_suffix(section.start_sample, section.end_sample)}.wav"
    )


def test_a_custom_template_names_the_written_mixdown(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _commit_source(store)
    _commit_separation(store)
    destination = _destination(tmp_path)

    result = run_mixdown_job(
        _context(),
        artifacts=store,
        media=_RecordingMedia(),  # type: ignore[arg-type]
        snapshot=_snapshot(store),
        fmt=ExportFormat.WAV24,
        destination_dir=destination,
        template="{track}[ - {output}][ - {version}]",
    )

    assert result.path.name == "Song - Mixdown - Original.wav"


def test_the_job_sums_with_no_applied_gain_and_the_set_gain_deferred(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    _commit_source(store)
    _commit_separation(store)
    media = _RecordingMedia()

    _run(store, media, _snapshot(store), _destination(tmp_path))

    assert len(media.mix_calls) == 1
    call = media.mix_calls[0]
    assert call.presentation_gain_db == 0.0
    assert call.deferred_gain_db == STAGING_GAIN_DB
    assert call.fmt is MixFormat.FLAC
    assert [stem.role for stem in call.stems] == list(ROLES)


def test_a_six_stem_separation_mixes_guitar_and_piano_never_the_instrumental(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    _commit_source(store)
    six_roles = ("vocals", "drums", "bass", "guitar", "piano", "other")
    _commit_separation(store, roles=six_roles)
    media = _RecordingMedia()

    _run(store, media, _snapshot(store), _destination(tmp_path))

    assert len(media.mix_calls) == 1
    roles = [stem.role for stem in media.mix_calls[0].stems]
    assert roles == ["vocals", "drums", "bass", "guitar", "piano", "other"]
    assert "instrumental" not in roles


def test_the_second_stage_applies_the_set_gain_and_the_section(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _commit_source(store)
    _commit_separation(store)
    media = _RecordingMedia()
    section = Section(44_100, 88_200)

    _run(store, media, _snapshot(store, section=section), _destination(tmp_path))

    assert len(media.encode_calls) == 1
    call = media.encode_calls[0]
    assert call.gain_db == STAGING_GAIN_DB
    assert call.section == section


def test_the_manifest_records_the_mixdown_derivation(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _commit_source(store)
    _commit_separation(store)
    media = _RecordingMedia(peak_dbfs=-1.0)
    section = Section(44_100, 88_200)

    result = _run(store, media, _snapshot(store, section=section), _destination(tmp_path))

    manifest = result.manifest
    mixdown = manifest["mixdown"]
    assert isinstance(mixdown, dict)
    assert manifest["target"] == "mixdown:original"
    assert manifest["gain_db"] == STAGING_GAIN_DB
    assert manifest["normalization"] == "none"
    assert manifest["section"] == {
        "start_sample": 44_100,
        "end_sample": 88_200,
        "duration_s": 1.0,
    }
    assert mixdown["version"] == "original"
    assert mixdown["fingerprint"] == _snapshot(store).fingerprint
    assert mixdown["sum_peak_dbfs"] == -1.0
    assert mixdown["peak_dbfs"] == pytest.approx(-3.0)
    assert mixdown["clipping"] is False
    assert mixdown["channels"] == [
        {"role": "vocals", "gain_db": 0.0, "muted": False, "soloed": False},
        {"role": "drums", "gain_db": 0.0, "muted": False, "soloed": False},
        {"role": "bass", "gain_db": 0.0, "muted": False, "soloed": False},
        {"role": "other", "gain_db": 0.0, "muted": False, "soloed": False},
    ]


def test_a_hot_mixdown_records_a_positive_post_gain_peak(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _commit_source(store)
    _commit_separation(store, gain_db=2.0)
    media = _RecordingMedia(peak_dbfs=-0.5)

    result = _run(store, media, _snapshot(store), _destination(tmp_path))

    mixdown = result.manifest["mixdown"]
    assert isinstance(mixdown, dict)
    assert mixdown["peak_dbfs"] == pytest.approx(1.5)
    assert mixdown["clipping"] is True


def test_normalization_without_a_section_uses_the_post_gain_sum_peak(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    _commit_source(store)
    _commit_separation(store)
    media = _RecordingMedia(peak_dbfs=-3.0)
    events: list[tuple[float, str | None, str | None]] = []

    result = _run(
        store,
        media,
        _snapshot(store),
        _destination(tmp_path),
        events=events,
        normalize=True,
    )

    assert media.measure_peak_calls == []
    assert [stage for _, stage, _ in events].count("job.stage.export.measuring_peak") == 0
    assert media.encode_calls[0].gain_db == pytest.approx(2.0)
    manifest = result.manifest
    assert manifest["gain_db"] == STAGING_GAIN_DB
    assert manifest["normalization"] == "peak"
    assert manifest["normalization_target_dbfs"] == -1.0
    assert manifest["normalization_peak_dbfs"] == pytest.approx(-5.0)
    assert manifest["normalization_gain_db"] == pytest.approx(4.0)
    assert manifest["applied_gain_db"] == pytest.approx(2.0)
    mixdown = manifest["mixdown"]
    assert isinstance(mixdown, dict)
    assert mixdown["sum_peak_dbfs"] == pytest.approx(-3.0)
    assert mixdown["peak_dbfs"] == pytest.approx(-5.0)


def test_a_peak_already_at_the_target_needs_no_normalization_gain(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    _commit_source(store)
    _commit_separation(store)
    media = _RecordingMedia(peak_dbfs=1.0)

    result = _run(
        store,
        media,
        _snapshot(store),
        _destination(tmp_path),
        normalize=True,
    )

    assert result.manifest["normalization_peak_dbfs"] == pytest.approx(-1.0)
    assert result.manifest["normalization_gain_db"] == 0.0
    assert result.manifest["applied_gain_db"] == STAGING_GAIN_DB
    assert media.encode_calls[0].gain_db == STAGING_GAIN_DB


def test_a_section_normalization_measures_after_the_set_gain(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    _commit_source(store)
    _commit_separation(store)
    media = _RecordingMedia(peak_dbfs=-3.0, measured_peak_dbfs=-7.0)
    section = Section(44_100, 88_200)
    events: list[tuple[float, str | None, str | None]] = []

    result = _run(
        store,
        media,
        _snapshot(store, section=section),
        _destination(tmp_path),
        events=events,
        normalize=True,
    )

    assert media.measure_peak_calls == [(media.mix_calls[0].dst, section, STAGING_GAIN_DB)]
    assert media.encode_calls[0].gain_db == pytest.approx(4.0)
    manifest = result.manifest
    assert manifest["normalization"] == "peak"
    assert manifest["normalization_peak_dbfs"] == pytest.approx(-7.0)
    assert manifest["normalization_gain_db"] == pytest.approx(6.0)
    assert manifest["applied_gain_db"] == pytest.approx(4.0)
    mixdown = manifest["mixdown"]
    assert isinstance(mixdown, dict)
    assert mixdown["peak_dbfs"] == pytest.approx(-5.0)
    measuring = [event for event in events if event[1] == "job.stage.export.measuring_peak"]
    assert len(measuring) == 1
    encoding = [event for event in events if event[1] == "job.stage.export.encoding"]
    assert measuring[0][0] < encoding[-1][0]


def test_a_silent_sum_normalizes_with_no_gain_and_a_null_peak(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    _commit_source(store)
    _commit_separation(store)
    media = _RecordingMedia(peak_dbfs=float("-inf"))

    result = _run(
        store,
        media,
        _snapshot(store),
        _destination(tmp_path),
        normalize=True,
    )

    assert media.measure_peak_calls == []
    manifest = result.manifest
    assert manifest["normalization"] == "peak"
    assert manifest["normalization_peak_dbfs"] is None
    assert manifest["normalization_gain_db"] == 0.0
    assert manifest["applied_gain_db"] == STAGING_GAIN_DB
    assert media.encode_calls[0].gain_db == STAGING_GAIN_DB


def test_the_mixing_stage_is_reported_before_the_encoder(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _commit_source(store)
    _commit_separation(store)
    media = _RecordingMedia()
    events: list[tuple[float, str | None, str | None]] = []

    _run(store, media, _snapshot(store), _destination(tmp_path), events=events)

    codes = [stage for _, stage, _ in events]
    assert "job.stage.export.mixing" in codes
    assert "job.stage.export.encoding" in codes
    mixing = next(event for event in events if event[1] == "job.stage.export.mixing")
    assert mixing[2] == "job.detail.export.mixing_stems"
    assert all(left[0] <= right[0] for left, right in itertools.pairwise(events))


def test_staging_and_the_destination_partial_are_removed(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _commit_source(store)
    _commit_separation(store)
    destination = _destination(tmp_path)

    result = _run(store, _RecordingMedia(), _snapshot(store), destination)

    assert result.path.exists()
    assert not (store.staging_dir / "job-mixdown").exists()
    assert list(destination.glob("*.partial")) == []
    assert list(store.tmp_dir.glob("mix-*")) == []


def test_a_changed_fingerprint_fails_without_writing(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _commit_source(store)
    _commit_separation(store)
    destination = _destination(tmp_path)

    with pytest.raises(StemForgeError) as raised:
        _run(
            store,
            _RecordingMedia(),
            _snapshot(store, fingerprint="a-different-input-set"),
            destination,
        )

    assert raised.value.code == errors.EXPORT_MIXDOWN_SOURCE_CHANGED
    assert raised.value.retryable is False
    assert list(destination.iterdir()) == []
    assert not (store.staging_dir / "job-mixdown").exists()


def test_an_empty_audible_set_fails_without_writing(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _commit_source(store)
    _commit_separation(store)
    destination = _destination(tmp_path)
    muted = tuple(MixdownChannel(role, 0.0, True, False) for role in ROLES)

    with pytest.raises(StemForgeError) as raised:
        _run(store, _RecordingMedia(), _snapshot(store, channels=muted), destination)

    assert raised.value.code == errors.EXPORT_MIXDOWN_SILENT
    assert list(destination.iterdir()) == []
    assert not (store.staging_dir / "job-mixdown").exists()


def test_a_cancelled_job_leaves_no_staging_or_partial(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _commit_source(store)
    _commit_separation(store)
    destination = _destination(tmp_path)
    media = _RecordingMedia()
    media.cancel_in_encode = True

    with pytest.raises(JobCancelled):
        _run(store, media, _snapshot(store), destination)

    assert list(destination.iterdir()) == []
    assert not (store.staging_dir / "job-mixdown").exists()


def test_free_space_is_checked_for_staging_and_the_destination(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from stemforge.pipeline import export_job, mixdown_job

    store = _store(tmp_path)
    _commit_source(store)
    _commit_separation(store)
    destination = _destination(tmp_path)
    checks: list[Path] = []

    def record(path: Path, needed: int, *, floor: int = 0) -> None:
        del needed, floor
        checks.append(Path(path))

    monkeypatch.setattr(mixdown_job, "require_free_space", record)
    monkeypatch.setattr(export_job, "require_free_space", record)

    _run(store, _RecordingMedia(), _snapshot(store), destination)

    assert checks[0] == store.staging_dir / "job-mixdown"
    assert checks[1] == destination


def test_a_custom_destination_name_is_used_as_given(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _commit_source(store)
    _commit_separation(store)
    destination = _destination(tmp_path)
    snapshot = _snapshot(store)

    result = run_mixdown_job(
        _context(),
        artifacts=store,
        media=_RecordingMedia(),  # type: ignore[arg-type]
        snapshot=snapshot,
        fmt=ExportFormat.WAV24,
        destination_dir=destination,
        destination_name="My Balance.wav",
    )

    assert result.path.name == "My Balance.wav"
