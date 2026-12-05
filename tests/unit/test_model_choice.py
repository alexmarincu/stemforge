"""Separation model choice through the application facade and its persistence."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from pathlib import Path

import pytest

from stemforge.application import WorkspaceService
from stemforge.errors import StemForgeError
from stemforge.jobs.runner import JobRunner
from stemforge.models import ModelCatalog, ModelSpec, ModelStore, ModelWeightFile
from stemforge.platform.paths import AppPaths
from stemforge.settings import SettingsStore

pytestmark = pytest.mark.unit

STANDARD_PAYLOAD = b"standard-weights"
FINE_TUNED_PAYLOAD = b"fine-tuned-weights"
SIX_STEMS_PAYLOAD = b"six-stems-weights"
STANDARD_REVISION = "standard-revision"
FINE_TUNED_REVISION = "fine-tuned-revision"
SIX_STEMS_REVISION = "six-stems-revision"


def _file(filename: str, payload: bytes, *, stem: str | None = None) -> ModelWeightFile:
    return ModelWeightFile(
        filename=filename,
        size_bytes=len(payload),
        sha256=hashlib.sha256(payload).hexdigest(),
        download_url=f"https://example.invalid/{filename}",
        source_url=f"https://example.invalid/{filename}",
        stem=stem,
    )


def _spec(
    name: str,
    revision: str,
    files: tuple[tuple[str, bytes, str | None], ...],
    stems: tuple[str, ...] = ("vocals", "drums", "bass", "other"),
) -> ModelSpec:
    return ModelSpec(
        name=name,
        repo_id=f"example/{name}",
        revision=revision,
        stems=stems,
        files=tuple(_file(filename, payload, stem=stem) for filename, payload, stem in files),
        licence="test only",
        licence_notice="test only",
        licence_notice_version=1,
    )


def _tiny_specs() -> tuple[ModelSpec, ...]:
    return (
        _spec(
            "htdemucs",
            STANDARD_REVISION,
            (("standard-weights.safetensors", STANDARD_PAYLOAD, None),),
        ),
        _spec(
            "htdemucs_ft",
            FINE_TUNED_REVISION,
            tuple(
                (f"ft-{role}.safetensors", FINE_TUNED_PAYLOAD, role)
                for role in ("vocals", "drums", "bass", "other")
            ),
        ),
        _spec(
            "htdemucs_6s",
            SIX_STEMS_REVISION,
            (("six-weights.safetensors", SIX_STEMS_PAYLOAD, None),),
            stems=("vocals", "drums", "bass", "other", "guitar", "piano"),
        ),
    )


def _catalog(tmp_path: Path) -> tuple[ModelCatalog, AppPaths]:
    paths = AppPaths.for_home(tmp_path / "home").ensure()
    return ModelCatalog(paths, specs=_tiny_specs()), paths


def _service(tmp_path: Path) -> tuple[WorkspaceService, SettingsStore, AppPaths]:
    paths = AppPaths.for_home(tmp_path / "home").ensure()
    settings = SettingsStore(paths)
    return WorkspaceService(settings, paths=paths), settings, paths


def _model_service(
    tmp_path: Path,
) -> tuple[WorkspaceService, SettingsStore, AppPaths, ModelCatalog]:
    catalog, paths = _catalog(tmp_path)
    settings = SettingsStore(paths)
    service = WorkspaceService(
        settings,
        paths=paths,
        runner=JobRunner(paths=paths),
        model_catalog=catalog,
    )
    return service, settings, paths, catalog


def _write_settings(paths: AppPaths, payload: object) -> None:
    (paths.config / "settings.json").write_text(json.dumps(payload), encoding="utf-8")


@pytest.mark.unit
def test_the_preferred_model_defaults_to_standard(tmp_path: Path) -> None:
    service, _, _ = _service(tmp_path)

    assert service.preferred_separation_model() == "htdemucs"


@pytest.mark.unit
def test_a_persisted_unknown_model_falls_back_to_standard_without_recovery(
    tmp_path: Path,
) -> None:
    paths = AppPaths.for_home(tmp_path / "home").ensure()
    _write_settings(
        paths,
        {"schema_version": 1, "models": {"separation_model": "htdemucs_missing"}},
    )

    store = SettingsStore(paths)

    assert store.separation_model == "htdemucs"
    assert list(paths.config.glob("settings.corrupt-*")) == []
    assert store.path.is_file()


@pytest.mark.unit
def test_a_non_string_preferred_model_falls_back_to_standard(tmp_path: Path) -> None:
    paths = AppPaths.for_home(tmp_path / "home").ensure()
    _write_settings(paths, {"schema_version": 1, "models": {"separation_model": 7}})

    store = SettingsStore(paths)

    assert store.separation_model == "htdemucs"


@pytest.mark.unit
def test_a_valid_preferred_model_round_trips(tmp_path: Path) -> None:
    service, settings, paths = _service(tmp_path)

    service.set_preferred_separation_model("htdemucs_ft")

    assert service.preferred_separation_model() == "htdemucs_ft"
    assert settings.separation_model == "htdemucs_ft"
    assert service.model_spec().name == "htdemucs_ft"
    assert service.model_status().name == "htdemucs_ft"
    assert service.models.spec.name == "htdemucs_ft"
    reloaded = SettingsStore(paths)
    assert reloaded.separation_model == "htdemucs_ft"
    payload = json.loads((paths.config / "settings.json").read_text(encoding="utf-8"))
    assert payload["models"]["separation_model"] == "htdemucs_ft"


@pytest.mark.unit
def test_setting_an_unknown_model_is_rejected(tmp_path: Path) -> None:
    service, settings, _ = _service(tmp_path)

    with pytest.raises(ValueError, match="htdemucs_missing"):
        service.set_preferred_separation_model("htdemucs_missing")

    assert settings.separation_model == "htdemucs"


class _Response:
    def __init__(self, payload: bytes) -> None:
        self._payload = payload
        self._offset = 0
        self.status = 200
        self.headers = {"Content-Length": str(len(payload))}

    def read(self, size: int = -1, /) -> bytes:
        limit = len(self._payload) if size < 0 else size
        chunk = self._payload[self._offset : self._offset + limit]
        self._offset += len(chunk)
        return chunk

    def close(self) -> None:
        pass


def _install(store: ModelStore, payload: bytes) -> None:
    data: bytes | dict[str, bytes]
    if len(store.spec.files) == 1:
        data = payload
    else:
        data = {file.filename: payload for file in store.spec.files}
    store.install_bytes(data)


def _transport(payloads: Mapping[str, bytes]):
    def send(url: str, headers: Mapping[str, str] | None = None) -> _Response:
        del headers
        filename = url.rsplit("/", 1)[-1]
        return _Response(payloads[filename])

    return send


@pytest.mark.unit
def test_the_catalog_lists_three_models_with_labels_sizes_and_status(tmp_path: Path) -> None:
    service, _, _, catalog = _model_service(tmp_path)

    views = service.separation_models()

    assert [view.name for view in views] == ["htdemucs", "htdemucs_ft", "htdemucs_6s"]
    assert [view.label.key for view in views] == [
        "separation.model.standard",
        "separation.model.fine_tuned",
        "separation.model.six_stems",
    ]
    assert [view.name for view in views] == [
        "htdemucs",
        "htdemucs_ft",
        "htdemucs_6s",
    ]
    assert [view.stems for view in views] == [
        ("vocals", "drums", "bass", "other"),
        ("vocals", "drums", "bass", "other"),
        ("vocals", "drums", "bass", "other", "guitar", "piano"),
    ]
    assert [view.stem_count for view in views] == [4, 4, 6]
    assert [view.file_count for view in views] == [1, 4, 1]
    assert [view.total_size_bytes for view in views] == [
        len(STANDARD_PAYLOAD),
        4 * len(FINE_TUNED_PAYLOAD),
        len(SIX_STEMS_PAYLOAD),
    ]
    assert [view.slow for view in views] == [False, True, False]
    assert all(view.installed is False for view in views)
    assert catalog.names == ("htdemucs", "htdemucs_ft", "htdemucs_6s")


@pytest.mark.unit
def test_the_catalog_reports_each_models_installed_state(tmp_path: Path) -> None:
    service, _, _, catalog = _model_service(tmp_path)
    _install(catalog.store("htdemucs"), STANDARD_PAYLOAD)
    _install(catalog.store("htdemucs_ft"), FINE_TUNED_PAYLOAD)

    views = {view.name: view for view in service.separation_models()}

    assert views["htdemucs"].installed is True
    assert views["htdemucs"].verified is True
    assert views["htdemucs_ft"].installed is True
    assert views["htdemucs_ft"].verified is True
    assert views["htdemucs_6s"].installed is False


@pytest.mark.unit
def test_installing_a_named_model_installs_only_that_model(tmp_path: Path) -> None:
    service, _, _, catalog = _model_service(tmp_path)
    service.set_preferred_separation_model("htdemucs")
    transport = _transport(
        {
            f"ft-{role}.safetensors": FINE_TUNED_PAYLOAD
            for role in ("vocals", "drums", "bass", "other")
        }
    )
    service.runner.start()
    try:
        job_id = service.install_model(name="htdemucs_ft", accept_licence=True, transport=transport)
        assert service.runner.wait_idle(timeout=10) is True
    finally:
        service.runner.stop(timeout=10)

    snapshot = service.runner.snapshot(job_id)
    assert snapshot.state.value == "succeeded"
    assert snapshot.result_keys["model"] == "htdemucs_ft"
    assert catalog.store("htdemucs_ft").is_installed() is True
    assert catalog.store("htdemucs").is_installed() is False
    assert catalog.store("htdemucs_6s").is_installed() is False
    assert service.preferred_separation_model() == "htdemucs"


@pytest.mark.unit
def test_an_installed_model_needs_no_new_prompt(tmp_path: Path) -> None:
    service, _, _, catalog = _model_service(tmp_path)
    _install(catalog.store("htdemucs_ft"), FINE_TUNED_PAYLOAD)

    job_id = service.install_model(name="htdemucs_ft")

    assert job_id
    assert service.model_consent() is None
    assert [job.kind.value for job in service.runner.jobs()] == ["model_install"]


@pytest.mark.unit
def test_one_consent_covers_every_model_at_the_shared_notice_version(tmp_path: Path) -> None:
    service, _, _, _ = _model_service(tmp_path)

    service.accept_model_licence()

    assert service.model_consent_is_current(name="htdemucs") is True
    assert service.model_consent_is_current(name="htdemucs_ft") is True
    assert service.model_consent_is_current(name="htdemucs_6s") is True
    assert service.install_model(name="htdemucs_ft")


@pytest.mark.unit
def test_a_checksum_failure_on_one_model_never_blocks_another(tmp_path: Path) -> None:
    service, _, _, catalog = _model_service(tmp_path)
    _install(catalog.store("htdemucs"), STANDARD_PAYLOAD)
    _install(catalog.store("htdemucs_ft"), FINE_TUNED_PAYLOAD)
    standard = catalog.store("htdemucs")
    standard.path().write_bytes(b"x" * len(STANDARD_PAYLOAD))

    failed = service.verify_model("htdemucs")

    assert failed.verified is False
    assert failed.reason == "checksum"
    assert service.model_status("htdemucs").installed is False
    assert service.model_status("htdemucs_ft").installed is True
    assert service.install_model(name="htdemucs_ft")


@pytest.mark.unit
def test_the_injected_single_store_still_answers_the_default_model(tmp_path: Path) -> None:
    paths = AppPaths.for_home(tmp_path / "home").ensure()
    settings = SettingsStore(paths)
    store = ModelStore(paths, spec=_tiny_specs()[0])

    service = WorkspaceService(settings, paths=paths, models=store)

    assert service.model_spec().name == "htdemucs"
    assert service.model_status().name == "htdemucs"


# ---------------------------------------------------------------------------
# Separation selection and the committed manifest
# ---------------------------------------------------------------------------


class _FakeMedia:
    def probe(self, path: Path):
        from stemforge.engines.media import MediaInfo

        return MediaInfo(
            codec="pcm_f32le",
            sample_rate=44_100,
            channels=2,
            duration_s=1.0,
            format="wav",
            tags={},
        )

    def measure_waveform(self, path: Path, *, cancel, log):
        from stemforge.domain.waveform import WAVEFORM_BUCKET_COUNT
        from stemforge.engines.media import WaveformMeasurement

        del path, cancel, log
        return WaveformMeasurement(
            peak_dbfs=-1.0,
            duration_s=1.0,
            peaks=(0.891,) * WAVEFORM_BUCKET_COUNT,
        )

    def encode_preview(self, source: Path, destination: Path, **_: object) -> None:
        del source
        destination.write_bytes(b"preview")


class _FakeSeparation:
    version = "test"
    block_seconds = 480.0
    crossfade_seconds = 0.5
    overlap = 0.25
    shifts = 1

    def __init__(self) -> None:
        from stemforge.engines.separation import WeightFile

        self.model_name = ""
        self.model_files: tuple[WeightFile, ...] = ()

    def separate(
        self,
        canonical: Path,
        out_dir: Path,
        *,
        model_files,
        expected_stems,
        expected_duration_s,
        progress,
        cancel,
        log,
        threads=None,
        model_name="",
        model_revision="",
        env=None,
        timeout_s=None,
        on_spawn=None,
    ):
        from stemforge.engines.separation import SeparationOutputs

        del canonical, expected_duration_s, log, threads, model_revision, env, timeout_s
        del on_spawn
        cancel.check()
        self.model_name = model_name
        self.model_files = tuple(model_files)
        outputs = {}
        for role in (*expected_stems, "instrumental"):
            path = out_dir / f"{role}.wav"
            path.write_bytes(f"{role}-audio".encode())
            outputs[role] = path
            progress(0.5, "Separate", role)
        cancel.check()
        return SeparationOutputs(outputs=outputs)


def _file_entry(name: str, role: str, data: bytes) -> Mapping[str, object]:
    return {
        "path": name,
        "role": role,
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }


def _commit_source(store, source_id: str = "source-model-choice") -> None:
    from stemforge.artifacts import ArtifactStore

    assert isinstance(store, ArtifactStore)
    staging = store.stage(f"job-source-{source_id}")
    data = b"canonical-audio"
    (staging / "canonical.wav").write_bytes(data)
    (staging / "original_preview.mp3").write_bytes(b"original-preview")
    store.commit_source(
        staging,
        source_id,
        {
            "schema_version": 1,
            "kind": "source",
            "source_id": source_id,
            "metadata": {"title": "Song", "artist": "Artist"},
            "files": [
                _file_entry("canonical.wav", "canonical", data),
                _file_entry("original_preview.mp3", "preview", b"original-preview"),
            ],
        },
    )


def _track(source_id: str = "source-model-choice"):
    from stemforge.domain.models import OriginKind, Source, SourceMetadata, Track

    return Track(
        track_id="track-model-choice",
        source=Source(
            source_id=source_id,
            origin="/music/song.wav",
            origin_kind=OriginKind.FILE,
            metadata=SourceMetadata(title="Song", duration_s=1.0, sample_rate=44_100, channels=2),
        ),
        title="Song",
    )


def _separating_service(tmp_path: Path):
    from stemforge.application import ServiceEngines
    from stemforge.artifacts import ArtifactStore

    catalog, paths = _catalog(tmp_path)
    settings = SettingsStore(paths)
    artifacts = ArtifactStore(paths)
    runner = JobRunner(paths=paths)
    separation = _FakeSeparation()
    service = WorkspaceService(
        settings,
        paths=paths,
        artifacts=artifacts,
        runner=runner,
        engines=ServiceEngines(separation=separation, media=_FakeMedia()),
        model_catalog=catalog,
    )
    return service, settings, paths, artifacts, runner, separation, catalog


@pytest.mark.unit
def test_separate_runs_and_records_the_selected_model(tmp_path: Path) -> None:
    service, _, paths, artifacts, runner, separation, catalog = _separating_service(tmp_path)
    _install(catalog.store("htdemucs"), STANDARD_PAYLOAD)
    _install(catalog.store("htdemucs_ft"), FINE_TUNED_PAYLOAD)
    _commit_source(artifacts)
    service.set_preferred_separation_model("htdemucs_ft")
    track = _track()

    runner.start()
    try:
        service.separate(track)
        assert runner.wait_idle(timeout=10) is True
    finally:
        runner.stop(timeout=10)

    assert separation.model_name == "htdemucs_ft"
    assert [item.path for item in separation.model_files] == [
        catalog.store("htdemucs_ft").path(file) for file in catalog.store("htdemucs_ft").spec.files
    ]
    assert service.separation_model(track) == "htdemucs_ft"

    restarted = WorkspaceService(
        SettingsStore(paths),
        paths=paths,
        artifacts=artifacts,
        runner=JobRunner(paths=paths),
        model_catalog=catalog,
    )
    assert restarted.separation_model(track) == "htdemucs_ft"


@pytest.mark.unit
def test_switching_models_while_queued_submits_a_new_job_and_dedupes_the_same_model(
    tmp_path: Path,
) -> None:
    service, _, _, artifacts, _, _, catalog = _separating_service(tmp_path)
    _install(catalog.store("htdemucs"), STANDARD_PAYLOAD)
    _install(catalog.store("htdemucs_ft"), FINE_TUNED_PAYLOAD)
    _commit_source(artifacts)
    track = _track()

    standard = service.separate(track)
    service.set_preferred_separation_model("htdemucs_ft")
    fine_tuned = service.separate(track)

    assert fine_tuned != standard
    assert service.separate(track) == fine_tuned
    assert len(service.runner.jobs()) == 2


@pytest.mark.unit
def test_the_pending_latch_remembers_the_requested_model_not_the_selector(
    tmp_path: Path,
) -> None:
    service, _, _, artifacts, runner, separation, catalog = _separating_service(tmp_path)
    _install(catalog.store("htdemucs"), STANDARD_PAYLOAD)
    _commit_source(artifacts)
    track = _track()

    with pytest.raises(StemForgeError) as raised:
        service.separate(track, model="htdemucs_ft")

    assert raised.value.code == "separation.model_missing"
    assert raised.value.context is not None
    assert raised.value.context["model"] == "htdemucs_ft"
    assert service.pending_separation_model() == "htdemucs_ft"

    service.set_preferred_separation_model("htdemucs")
    _install(catalog.store("htdemucs_ft"), FINE_TUNED_PAYLOAD)
    runner.start()
    try:
        job_id = service.resubmit_pending_separation(track)
        assert job_id is not None
        assert runner.wait_idle(timeout=10) is True
    finally:
        runner.stop(timeout=10)

    assert separation.model_name == "htdemucs_ft"
    assert service.pending_separation_track_id() is None


@pytest.mark.unit
def test_an_unknown_explicit_model_is_rejected_without_submitting(tmp_path: Path) -> None:
    service, _, _, artifacts, _, _, _ = _separating_service(tmp_path)
    _commit_source(artifacts)

    with pytest.raises(ValueError, match="htdemucs_missing"):
        service.separate(_track(), model="htdemucs_missing")

    assert service.runner.jobs() == []
