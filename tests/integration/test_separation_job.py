"""Integration: the Separation Job around a real fake worker and real FFmpeg.

The worker is a subprocess script that writes four float32 stem WAVs with
distinct tones. The Job's model re-verification, protocol, probing, instrumental
sum, presentation gain, previews, manifest, and atomic promotion all run for
real; no torch, Demucs, weights, or network are involved.
"""

from __future__ import annotations

import hashlib
import logging
import struct
import subprocess
import sys
import threading
from array import array
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import pytest

from stemforge import errors
from stemforge.artifacts import ArtifactStore
from stemforge.domain.cancellation import CancelToken
from stemforge.domain.models import JobKind
from stemforge.domain.waveform import (
    WAVEFORM_BUCKET_COUNT,
    waveform_role,
    waveform_sidecar_name,
)
from stemforge.engines.media import FfmpegTool
from stemforge.engines.separation import WorkerSeparationEngine
from stemforge.errors import JobCancelled, StemForgeError
from stemforge.jobs.job import JobContext
from stemforge.models import ModelSpec, ModelStore, ModelWeightFile
from stemforge.pipeline.separation_job import SeparationSet, run_separation_job
from stemforge.pipeline.waveform import read_waveform_sidecar
from stemforge.platform import binaries
from stemforge.platform.paths import AppPaths

pytestmark = pytest.mark.integration

LOG = logging.getLogger("test.separation-job")
FAKE_WORKER = Path(__file__).resolve().parents[1] / "fixtures" / "fake_separation_worker.py"
STEMS = ("vocals", "drums", "bass", "other")
NON_VOCAL = ("drums", "bass", "other")
WEIGHTS = b"stemforge fake htdemucs weights for integration tests\n" * 4


def _run(argv: Sequence[str | Path]) -> None:
    result = subprocess.run(
        [str(argument) for argument in argv],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stderr


@pytest.fixture(scope="session")
def ffmpeg_path() -> Path:
    try:
        return binaries.ffmpeg()
    except FileNotFoundError as error:  # pragma: no cover - layer prerequisite
        pytest.fail(f"ffmpeg is required for this layer and was not found: {error}")


@pytest.fixture(scope="session")
def media(ffmpeg_path: Path) -> FfmpegTool:
    return FfmpegTool()


@pytest.fixture
def tone(ffmpeg_path: Path, tmp_path: Path) -> Path:
    target = tmp_path / "canonical-source.wav"
    _run(
        [
            ffmpeg_path,
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "aevalsrc=0.2*sin(2*PI*220*t)|0.2*sin(2*PI*220*t):s=44100:d=1:c=stereo",
            "-c:a",
            "pcm_f32le",
            target,
        ]
    )
    return target


def make_store(tmp_path: Path) -> ArtifactStore:
    return ArtifactStore(AppPaths.for_home(tmp_path / "home").ensure())


def make_models(store: ArtifactStore) -> ModelStore:
    spec = ModelSpec(
        name="htdemucs",
        repo_id="adefossez/HTDemucs",
        revision="cbc8a9b1a87023b7fd74e7b3412e6321c0eab003",
        stems=STEMS,
        files=(
            ModelWeightFile(
                filename="fake.safetensors",
                size_bytes=len(WEIGHTS),
                sha256=hashlib.sha256(WEIGHTS).hexdigest(),
                download_url="https://example.invalid/htdemucs.safetensors",
                source_url="https://example.invalid/htdemucs",
            ),
        ),
        licence="test only",
        licence_notice="test only",
    )
    return ModelStore(store.paths, spec=spec)


def make_six_models(store: ArtifactStore) -> ModelStore:
    weights = WEIGHTS + b"six stems\n"
    spec = ModelSpec(
        name="htdemucs_6s",
        repo_id="adefossez/HTDemucs-6s",
        revision="3c5ee475be622df764938de97e4281a7b07ffa58",
        stems=("vocals", "drums", "bass", "other", "guitar", "piano"),
        files=(
            ModelWeightFile(
                filename="fake-six.safetensors",
                size_bytes=len(weights),
                sha256=hashlib.sha256(weights).hexdigest(),
                download_url="https://example.invalid/htdemucs-6s.safetensors",
                source_url="https://example.invalid/htdemucs-6s",
            ),
        ),
        licence="test only",
        licence_notice="test only",
    )
    models = ModelStore(store.paths, spec=spec)
    models.install_bytes(weights)
    return models


def make_bag_models(store: ArtifactStore) -> ModelStore:
    payloads = {
        "drums": b"bag-drums-weights" * 32,
        "bass": b"bag-bass-weights" * 40,
        "other": b"bag-other-weights" * 48,
        "vocals": b"bag-vocals-weights" * 56,
    }
    spec = ModelSpec(
        name="htdemucs_ft",
        repo_id="adefossez/HTDemucs-ft",
        revision="d74ac89c3a1e874fc78f152555cf4d8533f06cd4",
        stems=STEMS,
        files=tuple(
            ModelWeightFile(
                filename=f"{stem}.safetensors",
                size_bytes=len(payload),
                sha256=hashlib.sha256(payload).hexdigest(),
                download_url=f"https://example.invalid/{stem}.safetensors",
                source_url=f"https://example.invalid/{stem}.safetensors",
                stem=stem,
            )
            for stem, payload in payloads.items()
        ),
        licence="test only",
        licence_notice="test only",
    )
    models = ModelStore(store.paths, spec=spec)
    models.install_bytes({file.filename: payloads[file.stem or ""] for file in spec.files})
    return models


def entry(path: Path, role: str) -> dict[str, object]:
    data = path.read_bytes()
    return {
        "path": path.name,
        "role": role,
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }


def commit_source(store: ArtifactStore, canonical: Path, source_id: str = "src-separation") -> str:
    staging = store.stage("job-source")
    target = staging / "canonical.wav"
    target.write_bytes(canonical.read_bytes())
    store.commit_source(
        staging,
        source_id,
        {
            "schema_version": 1,
            "kind": "source",
            "source_id": source_id,
            "created_at": datetime(2026, 11, 16, 12, 0, tzinfo=UTC).isoformat(),
            "metadata": {"title": "Separation Fixture", "artist": "StemForge Tests"},
            "files": [entry(target, "canonical")],
        },
    )
    return source_id


def job_context(
    job_id: str,
    *,
    cancel: CancelToken | None = None,
    events: list[tuple[float, str | None, str | None]] | None = None,
) -> JobContext:
    def update(progress) -> None:
        if events is not None:
            events.append((progress.fraction, progress.stage, progress.detail))

    return JobContext(
        job_id=job_id,
        kind=JobKind.SEPARATE,
        cancel=cancel if cancel is not None else CancelToken(),
        log=LOG,
        update=update,
    )


def fake_engine(mode: str, marker: Path | None = None) -> WorkerSeparationEngine:
    argv = [sys.executable, str(FAKE_WORKER), "--mode", mode]
    if marker is not None:
        argv.extend(["--marker", str(marker)])
    return WorkerSeparationEngine(argv=argv, poll_interval_s=0.01, cancel_grace_s=2.0)


def separate(
    store: ArtifactStore,
    engine: WorkerSeparationEngine,
    media: FfmpegTool,
    models: ModelStore,
    source_id: str,
    *,
    job_id: str = "job-separation",
    events: list[tuple[float, str | None, str | None]] | None = None,
    cancel: CancelToken | None = None,
) -> SeparationSet:
    return run_separation_job(
        job_context(job_id, events=events, cancel=cancel),
        artifacts=store,
        engine=engine,
        media=media,
        models=models,
        source_id=source_id,
        threads=1,
        title="Separation Fixture",
        artist="StemForge Tests",
    )


def read_float_wav(path: Path) -> tuple[int, int, tuple[float, ...]]:
    data = path.read_bytes()
    assert data[:4] == b"RIFF", path
    assert data[8:12] == b"WAVE", path
    offset = 12
    fmt: tuple[int, int] | None = None
    while offset + 8 <= len(data):
        chunk_id = data[offset : offset + 4]
        size = struct.unpack("<I", data[offset + 4 : offset + 8])[0]
        body = data[offset + 8 : offset + 8 + size]
        if chunk_id == b"fmt ":
            tag, channels, rate = struct.unpack("<HHI", body[:8])
            assert tag == 3, f"not float32: {tag}"
            fmt = (channels, rate)
        elif chunk_id == b"data":
            assert fmt is not None
            channels, rate = fmt
            values = array("f")
            values.frombytes(body[: len(body) - (len(body) % 4)])
            return channels, rate, tuple(values)
        offset += 8 + size + (size & 1)
    raise AssertionError(f"WAV has no data chunk: {path}")


def assert_instrumental_is_the_non_vocal_sum(
    artifact_dir: Path, stems: Sequence[str] = STEMS
) -> None:
    channels, rate, instrumental = read_float_wav(artifact_dir / "instrumental.wav")
    assert channels == 2
    assert rate == 44_100
    sums = [0.0] * len(instrumental)
    for role in stems:
        if role == "vocals":
            continue
        stem_channels, stem_rate, samples = read_float_wav(artifact_dir / f"{role}.wav")
        assert (stem_channels, stem_rate) == (channels, rate)
        assert len(samples) == len(instrumental)
        for index, value in enumerate(samples):
            sums[index] += value
    worst = max(abs(value - expected) for value, expected in zip(instrumental, sums, strict=True))
    assert worst <= 1e-3


# ---------------------------------------------------------------------------
# Success
# ---------------------------------------------------------------------------


def test_four_stems_and_instrumental_commit_atomically(
    tmp_path: Path,
    tone: Path,
    media: FfmpegTool,
) -> None:
    store = make_store(tmp_path)
    source_id = commit_source(store, tone)
    models = make_models(store)
    models.install_bytes(WEIGHTS)
    events: list[tuple[float, str | None, str | None]] = []
    marker = tmp_path / "worker-spawned"

    result = separate(
        store,
        fake_engine("ok", marker),
        media,
        models,
        source_id,
        events=events,
    )

    assert marker.is_file()
    assert result.artifact.source_id == source_id
    assert not (store.staging_dir / "job-separation").exists()
    assert result.artifact.directory == store.sources_dir / source_id / "stems"
    assert result.artifact.manifest_path.is_file()

    for role in (*STEMS, "instrumental"):
        path = result.artifact.path_for(role)
        assert path is not None, role
        assert path.is_file(), role
        info = media.probe(path)
        assert info.codec == "pcm_f32le"
        assert info.sample_rate == 44_100
        assert info.channels == 2
        assert abs(info.duration_s - 1.0) <= 0.050
        assert result.master(role) == path

    for role in (*STEMS, "instrumental"):
        preview = result.artifact.path_for(f"{role}_preview")
        assert preview is not None, role
        assert preview.is_file(), role
        info = media.probe(preview)
        assert info.codec == "mp3"
        assert abs(info.duration_s - 1.0) <= 0.050

    assert_instrumental_is_the_non_vocal_sum(result.artifact.directory)

    manifest = result.artifact.manifest
    assert manifest["kind"] == "separation"
    assert manifest["engine"] == "demucs"
    assert manifest["engine_version"] == "4.1.0"
    assert manifest["model"] == "htdemucs"
    assert manifest["model_revision"] == models.spec.revision
    assert manifest["weights_sha256"] == models.spec.primary_file.sha256
    assert manifest["instrumental"].startswith("float32 sum")
    assert isinstance(manifest["gain_db"], float)
    plan = manifest["block_plan"]
    assert isinstance(plan, dict)
    assert plan["shifts"] == 0
    assert plan["block_seconds"] == 480.0
    assert plan["crossfade_seconds"] == 1.0
    fingerprint = manifest["block_plan_fingerprint"]
    assert isinstance(fingerprint, str)
    assert len(fingerprint) == 64
    assert fingerprint == plan["fingerprint"]
    assert manifest["validation"]["ok"] is True

    assert not list(result.artifact.directory.glob("*.partial*"))
    assert sorted(result.stems) == sorted(STEMS)
    assert sorted(result.previews) == sorted([*STEMS, "instrumental"])

    fractions = [fraction for fraction, _stage, _detail in events]
    assert fractions == sorted(fractions)
    assert fractions[-1] == 1.0
    stages = {stage for _fraction, stage, _detail in events}
    assert {
        "Verify",
        "Separate",
        "Validate",
        "Gain",
        "Previews",
        "Saving",
        "Done",
    } <= stages


def test_every_output_commits_a_waveform_sidecar(
    tmp_path: Path,
    tone: Path,
    media: FfmpegTool,
) -> None:
    store = make_store(tmp_path)
    source_id = commit_source(store, tone)
    models = make_models(store)
    models.install_bytes(WEIGHTS)

    result = separate(store, fake_engine("ok"), media, models, source_id)

    listed = {(item["role"], item["path"]) for item in result.artifact.manifest["files"]}
    for role in (*STEMS, "instrumental"):
        sidecar = result.artifact.path_for(waveform_role(role))
        assert sidecar is not None, role
        assert sidecar.is_file(), role
        assert (waveform_role(role), waveform_sidecar_name(role)) in listed
        envelope = read_waveform_sidecar(sidecar)
        assert envelope is not None, role
        assert envelope.duration_s > 0.0
        assert len(envelope.peaks) == WAVEFORM_BUCKET_COUNT
        assert max(envelope.peaks) > 0.0


def test_a_bag_manifest_records_every_file_and_its_designated_stem(
    tmp_path: Path,
    tone: Path,
    media: FfmpegTool,
) -> None:
    from stemforge.pipeline.separation_job import weights_fingerprint

    store = make_store(tmp_path)
    source_id = commit_source(store, tone)
    models = make_bag_models(store)

    result = separate(store, fake_engine("ok"), media, models, source_id)

    manifest = result.artifact.manifest
    assert manifest["model"] == "htdemucs_ft"
    assert manifest["stems"] == list(STEMS)
    assert manifest["outputs"] == [*STEMS, "instrumental"]
    assert [item["filename"] for item in manifest["weights"]] == [
        "drums.safetensors",
        "bass.safetensors",
        "other.safetensors",
        "vocals.safetensors",
    ]
    assert [item["stem"] for item in manifest["weights"]] == [
        "drums",
        "bass",
        "other",
        "vocals",
    ]
    assert manifest["weights_sha256"] == weights_fingerprint(models.spec)
    assert manifest["weights_sha256"] != models.spec.files[0].sha256


def test_the_block_plan_fingerprint_changes_when_any_weight_file_changes() -> None:
    import dataclasses

    from stemforge.pipeline.separation_job import weights_fingerprint

    baseline = make_bag_spec_for_fingerprint()
    changed = dataclasses.replace(
        baseline,
        files=(
            baseline.files[0],
            baseline.files[1],
            baseline.files[2],
            dataclasses.replace(baseline.files[3], sha256="c" * 64),
        ),
    )

    assert weights_fingerprint(baseline) != weights_fingerprint(changed)


def make_bag_spec_for_fingerprint() -> ModelSpec:
    return ModelSpec(
        name="htdemucs_ft",
        repo_id="example/HTDemucs-ft",
        revision="rev",
        stems=STEMS,
        files=tuple(
            ModelWeightFile(
                filename=f"{stem}.safetensors",
                size_bytes=1,
                sha256=hashlib.sha256(stem.encode()).hexdigest(),
                download_url=f"https://example.invalid/{stem}",
                source_url=f"https://example.invalid/{stem}",
                stem=stem,
            )
            for stem in STEMS
        ),
        licence="test",
        licence_notice="test",
    )


def test_the_job_rejects_an_output_set_the_model_does_not_declare(
    tmp_path: Path,
    tone: Path,
    media: FfmpegTool,
) -> None:
    from stemforge.engines.separation import SeparationOutputs

    class ExtraOutputEngine:
        block_seconds = 480.0
        crossfade_seconds = 1.0
        overlap = 0.25
        shifts = 0

        def separate(
            self,
            canonical: Path,
            out_dir: Path,
            **kwargs: object,
        ) -> SeparationOutputs:
            del canonical, kwargs
            expected = ("vocals", "drums", "bass", "other", "instrumental")
            outputs: dict[str, Path] = {}
            for role in (*expected, "guitar"):
                path = out_dir / f"{role}.wav"
                path.write_bytes(b"wav")
                outputs[role] = path
            return SeparationOutputs(outputs=outputs)

    store = make_store(tmp_path)
    source_id = commit_source(store, tone)
    models = make_models(store)
    models.install_bytes(WEIGHTS)

    with pytest.raises(StemForgeError) as raised:
        separate(
            store,
            ExtraOutputEngine(),  # type: ignore[arg-type]
            media,
            models,
            source_id,
        )

    assert raised.value.code == errors.SEPARATION_OUTPUT_INVALID
    assert "guitar" in (raised.value.detail or "")
    assert store.find_separation(source_id) is None


def test_six_stems_commit_every_model_output_and_the_manifest_records_the_set(
    tmp_path: Path,
    tone: Path,
    media: FfmpegTool,
) -> None:
    store = make_store(tmp_path)
    source_id = commit_source(store, tone)
    models = make_six_models(store)
    roles = ("vocals", "drums", "bass", "other", "guitar", "piano")

    result = separate(store, fake_engine("six"), media, models, source_id)

    for role in (*roles, "instrumental"):
        path = result.artifact.path_for(role)
        assert path is not None, role
        assert path.is_file(), role
        info = media.probe(path)
        assert info.codec == "pcm_f32le"
        assert abs(info.duration_s - 1.0) <= 0.050
        preview = result.artifact.path_for(f"{role}_preview")
        assert preview is not None, role
        assert preview.is_file(), role

    assert_instrumental_is_the_non_vocal_sum(result.artifact.directory, roles)
    assert sorted(result.stems) == sorted(roles)
    assert sorted(result.previews) == sorted([*roles, "instrumental"])
    listed = {(item["role"], item["path"]) for item in result.artifact.manifest["files"]}
    for role in (*roles, "instrumental"):
        sidecar = result.artifact.path_for(waveform_role(role))
        assert sidecar is not None, role
        assert sidecar.is_file(), role
        assert (waveform_role(role), waveform_sidecar_name(role)) in listed
        assert read_waveform_sidecar(sidecar) is not None

    manifest = result.artifact.manifest
    assert manifest["model"] == "htdemucs_6s"
    assert manifest["model_revision"] == models.spec.revision
    assert manifest["stems"] == list(roles)
    assert manifest["outputs"] == [*roles, "instrumental"]
    assert manifest["weights"] == [
        {
            "filename": models.spec.primary_file.filename,
            "sha256": models.spec.primary_file.sha256,
            "stem": None,
        }
    ]
    assert manifest["weights_sha256"] == models.spec.primary_file.sha256


def test_re_separation_replaces_the_previous_set(
    tmp_path: Path,
    tone: Path,
    media: FfmpegTool,
) -> None:
    store = make_store(tmp_path)
    source_id = commit_source(store, tone)
    models = make_models(store)
    models.install_bytes(WEIGHTS)

    first = separate(store, fake_engine("ok"), media, models, source_id, job_id="job-first")
    second = separate(store, fake_engine("ok"), media, models, source_id, job_id="job-second")

    assert first.artifact.directory == second.artifact.directory
    assert store.find_separation(source_id) is not None
    assert not (store.staging_dir / "job-first").exists()
    assert not (store.staging_dir / "job-second").exists()


# ---------------------------------------------------------------------------
# Cancel and model refusal
# ---------------------------------------------------------------------------


def test_cancel_discards_staging_and_keeps_the_last_successful_set(
    tmp_path: Path,
    tone: Path,
    media: FfmpegTool,
) -> None:
    store = make_store(tmp_path)
    source_id = commit_source(store, tone)
    models = make_models(store)
    models.install_bytes(WEIGHTS)
    first = separate(store, fake_engine("ok"), media, models, source_id, job_id="job-first")

    cancel = CancelToken()
    timer = threading.Timer(0.3, cancel.cancel)
    timer.start()
    try:
        with pytest.raises(JobCancelled):
            separate(
                store,
                fake_engine("hang"),
                media,
                models,
                source_id,
                job_id="job-cancelled",
                cancel=cancel,
            )
    finally:
        timer.cancel()

    assert not (store.staging_dir / "job-cancelled").exists()
    current = store.find_separation(source_id)
    assert current is not None
    assert current.manifest["created_at"] == first.artifact.manifest["created_at"]
    assert not list(first.artifact.directory.rglob("*.partial*"))


def test_a_missing_model_is_refused_before_the_worker_spawns(
    tmp_path: Path,
    tone: Path,
    media: FfmpegTool,
) -> None:
    store = make_store(tmp_path)
    source_id = commit_source(store, tone)
    models = make_models(store)
    marker = tmp_path / "worker-spawned"

    with pytest.raises(StemForgeError) as raised:
        separate(store, fake_engine("ok", marker), media, models, source_id)

    assert raised.value.code == errors.SEPARATION_MODEL_MISSING
    assert raised.value.context["reason"] == "absent"
    assert not marker.exists()
    assert not (store.staging_dir / "job-separation").exists()
    assert store.find_separation(source_id) is None


def test_a_tampered_model_is_refused_before_the_worker_spawns(
    tmp_path: Path,
    tone: Path,
    media: FfmpegTool,
) -> None:
    store = make_store(tmp_path)
    source_id = commit_source(store, tone)
    models = make_models(store)
    models.install_bytes(WEIGHTS)
    models.path().write_bytes(WEIGHTS + b"tampered")
    marker = tmp_path / "worker-spawned"

    with pytest.raises(StemForgeError) as raised:
        separate(store, fake_engine("ok", marker), media, models, source_id)

    assert raised.value.code == errors.SEPARATION_MODEL_MISSING
    assert raised.value.context["reason"] == "checksum"
    assert not marker.exists()
    assert not models.path().exists()
    assert not (store.staging_dir / "job-separation").exists()


def test_invalid_worker_output_fails_output_invalid_and_discards_staging(
    tmp_path: Path,
    tone: Path,
    media: FfmpegTool,
) -> None:
    store = make_store(tmp_path)
    source_id = commit_source(store, tone)
    models = make_models(store)
    models.install_bytes(WEIGHTS)

    with pytest.raises(StemForgeError) as raised:
        separate(store, fake_engine("bad-output"), media, models, source_id)

    assert raised.value.code == errors.SEPARATION_OUTPUT_INVALID
    assert "drums" in (raised.value.detail or "")
    assert not (store.staging_dir / "job-separation").exists()
    assert store.find_separation(source_id) is None


class _WaveformMedia:
    """Delegate media work while replacing the Waveform measurement of one role."""

    def __init__(self, inner: FfmpegTool, *, fail_on: str | None, peaks: tuple[float, ...] | None):
        self._inner = inner
        self._fail_on = fail_on
        self._peaks = peaks

    def measure_waveform(self, path: Path, *, cancel=None, log=None):
        if self._fail_on is not None and path.stem == self._fail_on:
            raise StemForgeError(errors.INTERNAL_UNEXPECTED, "injected Waveform failure")
        if self._peaks is not None:
            from stemforge.engines.media import WaveformMeasurement

            return WaveformMeasurement(peak_dbfs=-6.0, duration_s=1.0, peaks=self._peaks)
        return self._inner.measure_waveform(path, cancel=cancel, log=log)

    def __getattr__(self, name: str) -> object:
        return getattr(self._inner, name)


def test_a_waveform_measurement_failure_fails_the_job_and_discards_staging(
    tmp_path: Path,
    tone: Path,
    media: FfmpegTool,
) -> None:
    store = make_store(tmp_path)
    source_id = commit_source(store, tone)
    models = make_models(store)
    models.install_bytes(WEIGHTS)

    with pytest.raises(StemForgeError) as raised:
        separate(
            store,
            fake_engine("ok"),
            _WaveformMedia(media, fail_on="drums", peaks=None),  # type: ignore[arg-type]
            models,
            source_id,
        )

    assert raised.value.code == errors.INTERNAL_UNEXPECTED
    assert not (store.staging_dir / "job-separation").exists()
    assert store.find_separation(source_id) is None


def test_a_sidecar_write_failure_fails_the_job_and_discards_staging(
    tmp_path: Path,
    tone: Path,
    media: FfmpegTool,
) -> None:
    store = make_store(tmp_path)
    source_id = commit_source(store, tone)
    models = make_models(store)
    models.install_bytes(WEIGHTS)

    with pytest.raises(ValueError, match="exactly 1000 peaks"):
        separate(
            store,
            fake_engine("ok"),
            _WaveformMedia(media, fail_on=None, peaks=(0.5,) * 999),  # type: ignore[arg-type]
            models,
            source_id,
        )

    assert not (store.staging_dir / "job-separation").exists()
    assert store.find_separation(source_id) is None


def test_block_plan_fingerprint_changes_with_the_engine_plan() -> None:
    from stemforge.pipeline.separation_job import block_plan

    baseline = block_plan(
        duration_s=60.0,
        source_sha256="a" * 64,
        weights_sha256="b" * 64,
    )
    changed = block_plan(
        duration_s=60.0,
        source_sha256="a" * 64,
        weights_sha256="c" * 64,
    )

    assert baseline["fingerprint"] != changed["fingerprint"]
    assert baseline["blocks"] == 1


def test_block_count_uses_eight_minute_blocks_with_a_one_second_hop() -> None:
    from stemforge.pipeline.separation_job import block_plan

    plan = block_plan(duration_s=1800.0)

    assert plan["block_seconds"] == 480.0
    assert plan["crossfade_seconds"] == 1.0
    assert plan["blocks"] == 4
