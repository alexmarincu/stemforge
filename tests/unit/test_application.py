"""``WorkspaceService``: the headless application seam over settings and domain."""

from __future__ import annotations

import errno
import hashlib
import json
import threading
from collections.abc import Mapping
from pathlib import Path

import pytest

from warblekit.application import ServiceEngines, WorkspaceService
from warblekit.domain.models import JobState, OriginKind, Source, SourceMetadata, Track
from warblekit.domain.workspace import Workspace
from warblekit.errors import WarblekitError
from warblekit.jobs import Job, JobKind
from warblekit.jobs.runner import JobRunner
from warblekit.models import ModelCatalog, ModelSpec, ModelWeightFile
from warblekit.platform.paths import AppPaths
from warblekit.settings import SettingsStore

_STEMS = ("vocals", "drums", "bass", "other")


def _service(tmp_path: Path) -> tuple[WorkspaceService, SettingsStore, AppPaths]:
    paths = AppPaths.for_home(tmp_path / "home").ensure()
    settings = SettingsStore(paths)
    return WorkspaceService(settings, paths=paths), settings, paths


def _tiny_spec(name: str, payload: bytes) -> ModelSpec:
    """One pinned model whose single weight file is ``payload`` in memory."""
    return ModelSpec(
        name=name,
        repo_id=f"example/{name}",
        revision=f"{name}-revision",
        stems=_STEMS,
        files=(
            ModelWeightFile(
                filename=f"{name}.safetensors",
                size_bytes=len(payload),
                sha256=hashlib.sha256(payload).hexdigest(),
                download_url=f"https://example.invalid/{name}.safetensors",
                source_url=f"https://example.invalid/{name}.safetensors",
            ),
        ),
        licence="test licence",
        licence_notice="test notice",
    )


def _model_service(
    tmp_path: Path, specs: tuple[ModelSpec, ...]
) -> tuple[WorkspaceService, ModelCatalog]:
    paths = AppPaths.for_home(tmp_path / "home").ensure()
    catalog = ModelCatalog(paths, specs=specs)
    service = WorkspaceService(SettingsStore(paths), paths=paths, model_catalog=catalog)
    return service, catalog


class _MemoryResponse:
    """A binary response over bytes in memory, so no test opens a socket."""

    def __init__(self, payload: bytes) -> None:
        self._payload = payload
        self._offset = 0
        self.status = 200
        self.headers: Mapping[str, str] = {"Content-Length": str(len(payload))}

    def read(self, size: int = -1, /) -> bytes:
        limit = len(self._payload) - self._offset if size < 0 else size
        chunk = self._payload[self._offset : self._offset + limit]
        self._offset += len(chunk)
        return chunk

    def close(self) -> None:
        pass


class _MemoryTransport:
    """The install Job's transport seam, recording each request's Range header."""

    def __init__(self, payloads: Mapping[str, bytes]) -> None:
        self._payloads = dict(payloads)
        self.ranges: list[str | None] = []

    def __call__(self, url: str, headers: Mapping[str, str] | None = None) -> _MemoryResponse:
        self.ranges.append(None if headers is None else headers.get("Range"))
        return _MemoryResponse(self._payloads[url])


@pytest.mark.unit
def test_service_starts_with_an_empty_workspace(tmp_path: Path) -> None:
    service, _, _ = _service(tmp_path)

    snapshot = service.snapshot()

    assert snapshot.tracks == ()
    assert len(snapshot) == 0


@pytest.mark.unit
def test_paths_default_to_the_settings_store_paths(tmp_path: Path) -> None:
    paths = AppPaths.for_home(tmp_path / "home").ensure()
    settings = SettingsStore(paths)

    service = WorkspaceService(settings)

    assert service.paths == paths


@pytest.mark.unit
def test_recent_files_are_delegated_to_settings(tmp_path: Path) -> None:
    service, settings, _ = _service(tmp_path)
    settings.record_recent(
        source_id="src-1",
        title="Song",
        origin="/music/song.wav",
        origin_kind=OriginKind.FILE,
    )

    assert [entry.source_id for entry in service.recent_files()] == ["src-1"]
    assert service.remove_recent("src-1") is True
    assert service.recent_files() == ()
    assert service.remove_recent("src-1") is False


@pytest.mark.unit
def test_youtube_tool_versions_are_the_shipped_trio(tmp_path: Path) -> None:
    """About shows all three versions without starting Deno."""

    service, _, _ = _service(tmp_path)

    versions = service.youtube_tool_versions()
    assert set(versions) == {"yt_dlp", "yt_dlp_ejs", "deno"}
    assert versions["yt_dlp"]
    assert versions["yt_dlp_ejs"]
    assert versions["deno"] == "2.9.8"


@pytest.mark.unit
def test_artifact_store_uses_the_cache_cap_from_settings(tmp_path: Path) -> None:
    paths = AppPaths.for_home(tmp_path / "home").ensure()
    (paths.config / "settings.json").write_text(
        json.dumps({"schema_version": 1, "cache_cap_bytes": 12345}),
        encoding="utf-8",
    )
    settings = SettingsStore(paths)

    service = WorkspaceService(settings, paths=paths)

    assert service.artifacts.cap_bytes == 12345


@pytest.mark.unit
def test_model_gate_refuses_without_consent_before_submitting(tmp_path: Path) -> None:
    service, _, _ = _service(tmp_path)

    with pytest.raises(WarblekitError) as raised:
        service.install_model()

    assert raised.value.code == "separation.model_missing"
    assert raised.value.detail == "reason=consent"
    assert service.runner.jobs() == []
    assert service.model_status().needs_download is True


@pytest.mark.unit
def test_accepting_the_model_licence_records_the_pinned_version(tmp_path: Path) -> None:
    service, settings, _ = _service(tmp_path)

    consent = service.accept_model_licence()

    assert consent.version == 1
    assert consent.acknowledged is True
    assert service.model_consent_is_current() is True
    assert settings.model_consent() == consent
    assert service.model_status().installed is False


@pytest.mark.unit
def test_one_accepted_notice_covers_every_pinned_model(tmp_path: Path) -> None:
    service, settings, _ = _service(tmp_path)

    consent = service.accept_model_licence("htdemucs")

    assert service.model_consent() == consent
    assert settings.model_consent() == consent
    assert service.model_consent_is_current("htdemucs") is True
    assert service.model_consent_is_current("htdemucs_ft") is True
    assert service.model_consent_is_current("htdemucs_6s") is True


@pytest.mark.unit
def test_removing_a_model_deletes_only_its_weights_partials_and_marker(
    tmp_path: Path,
) -> None:
    standard = b"standard" * 1000
    six = b"six" * 1000
    service, catalog = _model_service(
        tmp_path,
        (_tiny_spec("htdemucs", standard), _tiny_spec("htdemucs_6s", six)),
    )
    store = catalog.store("htdemucs")
    other = catalog.store("htdemucs_6s")
    store.install_bytes(standard)
    other.install_bytes(six)
    store.partial_path().write_bytes(b"stale partial")

    freed = service.remove_model("htdemucs")

    assert freed == len(standard)
    assert store.path().exists() is False
    assert store.partial_path().exists() is False
    assert store.marker_path().exists() is False
    assert store.is_installed() is False
    assert service.model_status("htdemucs").needs_download is True
    assert other.is_installed() is True
    assert other.path().read_bytes() == six
    assert other.marker_path().is_file()


@pytest.mark.unit
def test_removing_the_preferred_model_keeps_it_selected(tmp_path: Path) -> None:
    payload = b"standard" * 1000
    service, catalog = _model_service(tmp_path, (_tiny_spec("htdemucs", payload),))
    catalog.store("htdemucs").install_bytes(payload)
    service.set_preferred_separation_model("htdemucs")

    assert service.remove_model() == len(payload)

    assert service.preferred_separation_model() == "htdemucs"
    assert service.model_status().needs_download is True


@pytest.mark.unit
def test_removal_keeps_the_permission_copy_and_hides_the_engine_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = b"standard" * 1000
    service, catalog = _model_service(tmp_path, (_tiny_spec("htdemucs", payload),))
    store = catalog.store("htdemucs")
    store.install_bytes(payload)
    weight = store.path()
    real_unlink = Path.unlink

    def fail_with(error: OSError):
        def unlink(self: Path, *args: object, **kwargs: object) -> None:
            if self == weight:
                raise error
            real_unlink(self, *args, **kwargs)

        return unlink

    monkeypatch.setattr(
        Path, "unlink", fail_with(PermissionError(errno.EACCES, "Permission denied", str(weight)))
    )
    with pytest.raises(WarblekitError) as permission:
        service.remove_model("htdemucs")
    assert permission.value.code == "storage.permission_denied"
    assert weight.exists() is True

    monkeypatch.setattr(
        Path, "unlink", fail_with(OSError(errno.EIO, "Input/output error", str(weight)))
    )
    with pytest.raises(WarblekitError) as other:
        service.remove_model("htdemucs")
    assert other.value.code == "internal.unexpected"
    assert other.value.code != "separation.engine_error"
    assert weight.exists() is True


@pytest.mark.unit
def test_an_install_after_removal_verifies_the_pins_through_the_install_job(
    tmp_path: Path,
) -> None:
    payload = b"standard" * 1000
    service, catalog = _model_service(tmp_path, (_tiny_spec("htdemucs", payload),))
    store = catalog.store("htdemucs")
    transport = _MemoryTransport({store.spec.primary_file.download_url: payload})
    service.accept_model_licence("htdemucs")
    service.runner.start()
    try:
        first = service.install_model("htdemucs", transport=transport)
        assert service.runner.wait_idle(30) is True
        assert service.runner.snapshot(first).state is JobState.SUCCEEDED
        assert store.verify().verified is True

        assert service.remove_model("htdemucs") == len(payload)

        second = service.install_model("htdemucs", transport=transport)
        assert service.runner.wait_idle(30) is True
        snapshot = service.runner.snapshot(second)
    finally:
        service.runner.stop(timeout=10)

    assert snapshot.state is JobState.SUCCEEDED
    assert store.verify().verified is True
    assert store.path().read_bytes() == payload
    assert transport.ranges == [None, None]


@pytest.mark.unit
def test_removal_is_refused_while_a_job_is_queued_or_running(tmp_path: Path) -> None:
    payload = b"standard" * 1000
    service, catalog = _model_service(tmp_path, (_tiny_spec("htdemucs", payload),))
    store = catalog.store("htdemucs")
    store.install_bytes(payload)
    gate = threading.Event()
    started = threading.Event()

    def wait(ctx) -> None:
        del ctx
        started.set()
        gate.wait(10)

    service.runner.submit(Job(kind=JobKind.SEPARATE, identity=("removal-busy",), run=wait))

    with pytest.raises(WarblekitError) as queued:
        service.remove_model("htdemucs")
    assert queued.value.code == "internal.unexpected"
    assert queued.value.detail == "reason=job_active"
    assert service.runner.jobs()[0].active is True
    assert store.path().read_bytes() == payload

    service.runner.start()
    try:
        assert started.wait(5) is True
        with pytest.raises(WarblekitError) as running:
            service.remove_model("htdemucs")
        assert running.value.code == "internal.unexpected"
        assert running.value.detail == "reason=job_active"
        assert store.is_installed() is True
        assert store.path().read_bytes() == payload
        assert service.runner.jobs()[0].active is True
        gate.set()
        assert service.runner.wait_idle(10) is True
    finally:
        gate.set()
        service.runner.stop(timeout=10)

    assert service.remove_model("htdemucs") == len(payload)
    assert store.is_installed() is False


@pytest.mark.unit
def test_youtube_toggle_and_notice_are_delegated_to_settings(tmp_path: Path) -> None:
    service, _, paths = _service(tmp_path)

    assert service.youtube_enabled() is True
    assert service.youtube_notice_acknowledged() is False

    service.set_youtube_enabled(False)
    service.accept_youtube_notice()

    assert service.youtube_enabled() is False
    assert service.youtube_notice_acknowledged() is True
    assert SettingsStore(paths).youtube_enabled is False
    assert SettingsStore(paths).youtube_notice_is_current() is True


@pytest.mark.unit
def test_keyboard_shortcuts_are_delegated_to_settings(tmp_path: Path) -> None:
    service, _, paths = _service(tmp_path)

    assert service.keyboard_shortcuts_enabled() is True

    service.set_keyboard_shortcuts_enabled(False)

    assert service.keyboard_shortcuts_enabled() is False
    assert SettingsStore(paths).keyboard_shortcuts is False


@pytest.mark.unit
def test_language_preference_is_delegated_to_settings(tmp_path: Path) -> None:
    service, _, paths = _service(tmp_path)

    assert service.language_preference() == "system"

    service.set_language_preference("ro")

    assert service.language_preference() == "ro"
    assert SettingsStore(paths).language == "ro"


@pytest.mark.unit
def test_submit_youtube_validates_then_submits_one_import_job(tmp_path: Path) -> None:
    paths = AppPaths.for_home(tmp_path / "home").ensure()
    settings = SettingsStore(paths)
    runner = JobRunner(paths=paths)
    service = WorkspaceService(
        settings,
        paths=paths,
        runner=runner,
        engines=ServiceEngines(media=object(), youtube=object()),  # type: ignore[arg-type]
    )

    job_id = service.submit_youtube("youtu.be/dQw4w9WgXcQ?t=5")

    jobs = runner.jobs()
    assert len(jobs) == 1
    assert jobs[0].job_id == job_id
    assert jobs[0].kind.value == "import_youtube"
    assert jobs[0].state.value == "queued"
    assert jobs[0].title == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"


@pytest.mark.unit
def test_a_second_youtube_submit_reuses_the_active_job(tmp_path: Path) -> None:
    paths = AppPaths.for_home(tmp_path / "home").ensure()
    settings = SettingsStore(paths)
    runner = JobRunner(paths=paths)
    service = WorkspaceService(
        settings,
        paths=paths,
        runner=runner,
        engines=ServiceEngines(media=object(), youtube=object()),  # type: ignore[arg-type]
    )

    first = service.submit_youtube("youtu.be/dQw4w9WgXcQ")
    second = service.submit_youtube("https://www.youtube.com/shorts/abcdefghijk")

    assert second == first
    assert len(runner.jobs()) == 1


@pytest.mark.unit
def test_opening_a_youtube_recent_entry_resubmits_its_import(tmp_path: Path) -> None:
    paths = AppPaths.for_home(tmp_path / "home").ensure()
    settings = SettingsStore(paths)
    runner = JobRunner(paths=paths)
    service = WorkspaceService(
        settings,
        paths=paths,
        runner=runner,
        engines=ServiceEngines(media=object(), youtube=object()),  # type: ignore[arg-type]
    )
    settings.record_recent(
        source_id="yt-dQw4w9WgXcQ",
        title="YouTube Song",
        origin="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        origin_kind=OriginKind.YOUTUBE,
    )

    job_id = service.open_recent("yt-dQw4w9WgXcQ")

    assert job_id is not None
    snapshot = runner.snapshot(job_id)
    assert snapshot.kind.value == "import_youtube"
    assert snapshot.state.value == "queued"


@pytest.mark.unit
def test_submit_youtube_refuses_a_playlist_before_any_job(tmp_path: Path) -> None:
    service, _, _ = _service(tmp_path)

    with pytest.raises(WarblekitError) as raised:
        service.submit_youtube("https://www.youtube.com/playlist?list=PL123")

    assert raised.value.code == "import.youtube_playlist"
    assert service.runner.jobs() == []


@pytest.mark.unit
def test_an_injected_workspace_is_the_one_the_service_reads(tmp_path: Path) -> None:
    workspace = Workspace()
    track = Track(
        track_id="track-injected",
        source=Source(
            source_id="src-injected",
            origin="/music/song.wav",
            origin_kind=OriginKind.FILE,
            metadata=SourceMetadata(title="Song"),
        ),
        title="Song",
    )
    workspace.add_track(track)
    paths = AppPaths.for_home(tmp_path / "home").ensure()

    service = WorkspaceService(SettingsStore(paths), paths=paths, workspace=workspace)

    assert service.snapshot().tracks == (track,)
