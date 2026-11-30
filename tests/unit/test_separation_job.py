"""The Separation Job reserves space and cache for every model output."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from stemforge import errors
from stemforge.application import ServiceEngines, WorkspaceService
from stemforge.artifacts import ArtifactStore, free_space_requirement
from stemforge.domain.models import JobKind, OriginKind, Source, SourceMetadata, Track
from stemforge.engines.media import MediaInfo
from stemforge.errors import StemForgeError
from stemforge.jobs.runner import JobRunner
from stemforge.models import ModelCatalog, ModelSpec, ModelWeightFile
from stemforge.platform.paths import AppPaths
from stemforge.settings import SettingsStore

pytestmark = pytest.mark.unit

SOURCE_ID = "source-six-estimate"
TRACK_ID = "track-six-estimate"
PAYLOAD = b"six-stem-weights" * 32
SIX_STEMS = ("vocals", "drums", "bass", "other", "guitar", "piano")


def _spec() -> ModelSpec:
    return ModelSpec(
        name="htdemucs_6s",
        repo_id="example/HTDemucs-6s",
        revision="six-revision",
        stems=SIX_STEMS,
        files=(
            ModelWeightFile(
                filename="six-weights.safetensors",
                size_bytes=len(PAYLOAD),
                sha256=hashlib.sha256(PAYLOAD).hexdigest(),
                download_url="https://example.invalid/six-weights.safetensors",
                source_url="https://example.invalid/six-weights.safetensors",
            ),
        ),
        licence="test licence",
        licence_notice="test notice",
        licence_notice_version=1,
    )


def _commit_source(store: ArtifactStore) -> Track:
    staging = store.stage("source-job")
    data = b"canonical-audio"
    canonical = staging / "canonical.wav"
    canonical.write_bytes(data)
    store.commit_source(
        staging,
        SOURCE_ID,
        {
            "schema_version": 1,
            "kind": "source",
            "source_id": SOURCE_ID,
            "metadata": {"title": "Song", "duration_s": 60.0},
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
    return Track(
        track_id=TRACK_ID,
        source=Source(
            source_id=SOURCE_ID,
            origin="/music/song.wav",
            origin_kind=OriginKind.FILE,
            metadata=SourceMetadata(title="Song", duration_s=60.0),
        ),
        title="Song",
    )


class _Media:
    def probe(self, path: Path) -> MediaInfo:
        del path
        return MediaInfo("pcm_f32le", 44_100, 2, 60.0, "wav", {})


class _StopAfterEstimate:
    """A Separation engine that stops once the Job has reserved its space."""

    def separate(self, *args: object, **kwargs: object) -> None:
        del args, kwargs
        raise StemForgeError(errors.SEPARATION_ENGINE_ERROR, "stop after estimate")


@pytest.mark.unit
def test_a_six_stem_separation_reserves_seven_outputs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    paths = AppPaths.for_home(tmp_path / "home").ensure()
    settings = SettingsStore(paths)
    store = ArtifactStore(paths)
    track = _commit_source(store)
    catalog = ModelCatalog(paths, specs=(_spec(),))
    catalog.store("htdemucs_6s").install_bytes(PAYLOAD)
    captured: dict[str, int] = {}

    def estimate(duration_s: float, *, outputs: int = 5) -> int:
        del duration_s
        captured["outputs"] = outputs
        return 123

    def require(path: Path, needed: int, *, floor: int = 0) -> None:
        del path, floor
        captured["needed"] = needed

    def enforce(needed: int) -> None:
        captured["reserved"] = needed

    monkeypatch.setattr("stemforge.pipeline.separation_job.estimate_separation_bytes", estimate)
    monkeypatch.setattr("stemforge.pipeline.separation_job.require_free_space", require)
    monkeypatch.setattr(store, "enforce_cap", enforce)

    runner = JobRunner(paths=paths)
    service = WorkspaceService(
        settings,
        paths=paths,
        artifacts=store,
        runner=runner,
        engines=ServiceEngines(
            separation=_StopAfterEstimate(),
            media=_Media(),  # type: ignore[arg-type]
        ),
        model_catalog=catalog,
    )
    runner.start()
    try:
        job_id = service.separate(track, model="htdemucs_6s")
        assert runner.wait_idle(timeout=10) is True
    finally:
        runner.stop(timeout=10)

    assert runner.snapshot(job_id).kind is JobKind.SEPARATE
    assert runner.snapshot(job_id).state.value == "failed"
    assert captured["outputs"] == 7
    assert captured["needed"] == free_space_requirement(123)
    assert captured["reserved"] == 123
    assert store.find_separation(SOURCE_ID) is None
    assert list(store.staging_dir.iterdir()) == []
