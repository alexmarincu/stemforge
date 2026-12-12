"""Integration: the model store through settings, the Job, and real hashing.

The "server" is a file in ``tmp_path``; the transport streams its bytes through
the same hashing, partial, ``os.replace``, and marker path production uses. No
test opens a socket, and every write stays under ``STEMFORGE_HOME``.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from pathlib import Path

import pytest

from stemforge import errors
from stemforge.application import WorkspaceService
from stemforge.artifacts import ArtifactStore
from stemforge.domain.models import JobState
from stemforge.errors import StemForgeError
from stemforge.models import ModelSpec, ModelStore, ModelWeightFile
from stemforge.platform.paths import AppPaths
from stemforge.settings import SettingsStore

pytestmark = pytest.mark.integration

PAYLOAD = (b"stemforge-model-integration\n" * 65_536)[: 2 * 1024 * 1024]
PAYLOAD_SHA256 = hashlib.sha256(PAYLOAD).hexdigest()


class _FileResponse:
    """A binary response that streams a file from a temp directory."""

    def __init__(self, source: Path, start: int = 0) -> None:
        self._handle = source.open("rb")
        self._handle.seek(start)
        self.status = 206 if start else 200
        self.headers = {
            "Content-Length": str(source.stat().st_size - start),
            "Content-Range": f"bytes {start}-{source.stat().st_size - 1}/{source.stat().st_size}",
        }

    def read(self, size: int = -1, /) -> bytes:
        return self._handle.read(size)

    def close(self) -> None:
        self._handle.close()


def _file_transport(source: Path) -> Callable[..., _FileResponse]:
    def transport(url: str, headers: Mapping[str, str] | None = None) -> _FileResponse:
        assert url
        start = 0
        if headers and (value := headers.get("Range")):
            start = int(value.removeprefix("bytes=").removesuffix("-"))
        return _FileResponse(source, start)

    return transport


def _spec(size: int, sha256: str) -> ModelSpec:
    return ModelSpec(
        name="htdemucs",
        repo_id="example/HTDemucs",
        revision="integration-revision",
        stems=("vocals", "drums", "bass", "other"),
        files=(
            ModelWeightFile(
                filename="integration-weights.safetensors",
                size_bytes=size,
                sha256=sha256,
                download_url="https://example.invalid/integration-weights.safetensors",
                source_url="https://example.invalid/integration-weights.safetensors",
            ),
        ),
        licence="test licence",
        licence_notice="test notice",
        licence_notice_version=1,
    )


@pytest.fixture
def home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[AppPaths, Path]:
    portable = tmp_path / "portable"
    monkeypatch.setenv("STEMFORGE_HOME", str(portable))
    paths = AppPaths.from_environment().ensure()
    return paths, portable


@pytest.fixture
def payload_file(tmp_path: Path) -> Path:
    source = tmp_path / "server" / "integration-weights.safetensors"
    source.parent.mkdir(parents=True)
    source.write_bytes(PAYLOAD)
    return source


def _service(paths: AppPaths) -> WorkspaceService:
    settings = SettingsStore(paths)
    return WorkspaceService(
        settings,
        paths=paths,
        models=ModelStore(paths, spec=_spec(len(PAYLOAD), PAYLOAD_SHA256)),
    )


def _entry(path: str, role: str, payload: bytes) -> dict[str, object]:
    return {
        "path": path,
        "role": role,
        "size": len(payload),
        "sha256": hashlib.sha256(payload).hexdigest(),
    }


def _commit_source(store: ArtifactStore, source_id: str) -> None:
    staging = store.stage("round-trip-source")
    (staging / "canonical.wav").write_bytes(b"canonical audio")
    store.commit_source(
        staging,
        source_id,
        {
            "title": "Round trip",
            "files": [_entry("canonical.wav", "canonical", b"canonical audio")],
        },
    )


def _commit_separation(store: ArtifactStore, source_id: str) -> None:
    staging = store.stage("round-trip-separation")
    vocals = b"vocals audio"
    instrumental = b"instrumental audio"
    (staging / "vocals.wav").write_bytes(vocals)
    (staging / "instrumental.wav").write_bytes(instrumental)
    store.commit_separation(
        staging,
        source_id,
        {
            "model": "htdemucs",
            "stems": ["vocals", "drums", "bass", "other"],
            "files": [
                _entry("vocals.wav", "vocals", vocals),
                _entry("instrumental.wav", "instrumental", instrumental),
            ],
        },
    )


def test_model_store_lives_under_stemforge_home(
    home: tuple[AppPaths, Path], payload_file: Path
) -> None:
    paths, portable = home
    service = _service(paths)

    assert service.models.root == portable / "data" / "models"

    service.accept_model_licence()
    runner = service.runner
    runner.start()
    try:
        job_id = service.install_model(transport=_file_transport(payload_file))
        assert runner.wait_idle(timeout=30) is True
        snapshot = runner.snapshot(job_id)
    finally:
        runner.stop()

    assert snapshot.state is JobState.SUCCEEDED
    assert snapshot.error_code is None
    assert service.models.path().read_bytes() == PAYLOAD
    assert service.models.path().is_relative_to(portable)
    assert not service.models.partial_path().exists()
    marker = json.loads(service.models.marker_path().read_text(encoding="utf-8"))
    assert marker["sha256"] == PAYLOAD_SHA256
    assert marker["size"] == len(PAYLOAD)
    assert marker["revision"] == "integration-revision"
    assert service.model_status().installed is True
    assert service.models.verify().verified is True


def test_consent_is_persisted_before_the_job_downloads(
    home: tuple[AppPaths, Path], payload_file: Path
) -> None:
    paths, _ = home
    service = _service(paths)

    with pytest.raises(StemForgeError) as refused:
        service.install_model(transport=_file_transport(payload_file))
    assert refused.value.code == errors.SEPARATION_MODEL_MISSING
    assert refused.value.detail == "reason=consent"
    assert service.runner.jobs() == []

    service.accept_model_licence()

    assert SettingsStore(paths).model_consent() is not None
    assert service.model_consent_is_current() is True


def test_tampering_after_install_is_caught_before_use(
    home: tuple[AppPaths, Path], payload_file: Path
) -> None:
    paths, _ = home
    service = _service(paths)
    service.accept_model_licence()
    runner = service.runner
    runner.start()
    try:
        job_id = service.install_model(transport=_file_transport(payload_file))
        assert runner.wait_idle(timeout=30) is True
        assert runner.snapshot(job_id).state is JobState.SUCCEEDED
    finally:
        runner.stop()

    tampered = bytearray(PAYLOAD)
    tampered[-1] ^= 0x01
    service.models.path().write_bytes(bytes(tampered))

    with pytest.raises(StemForgeError) as raised:
        service.models.require_verified()
    assert raised.value.code == errors.SEPARATION_MODEL_MISSING
    assert raised.value.detail == "reason=checksum"
    assert not service.models.path().exists()
    assert not service.models.marker_path().exists()
    assert service.model_status().needs_download is True


def test_install_remove_reinstall_round_trip_keeps_the_cached_separation(
    home: tuple[AppPaths, Path], payload_file: Path
) -> None:
    paths, _ = home
    service = _service(paths)
    store = service.models
    transport = _file_transport(payload_file)
    service.accept_model_licence()
    runner = service.runner
    runner.start()
    try:
        first = service.install_model(transport=transport)
        assert runner.wait_idle(timeout=30) is True
        assert runner.snapshot(first).state is JobState.SUCCEEDED

        assert store.path().read_bytes() == PAYLOAD
        assert store.marker_path().is_file()
        assert store.partial_path().exists() is False
        assert store.verify().verified is True

        store.partial_path().write_bytes(b"leftover")
        _commit_source(service.artifacts, "src-round-trip")
        _commit_separation(service.artifacts, "src-round-trip")

        freed = service.remove_model()

        assert freed == len(PAYLOAD)
        assert store.path().exists() is False
        assert store.partial_path().exists() is False
        assert store.marker_path().exists() is False
        assert service.model_status().needs_download is True
        cached = service.artifacts.find_separation("src-round-trip")
        assert cached is not None
        vocals = cached.path_for("vocals")
        assert vocals is not None
        assert vocals.read_bytes() == b"vocals audio"
        assert service.artifacts.find_source("src-round-trip") is not None

        second = service.install_model(transport=transport)
        assert runner.wait_idle(timeout=30) is True
        assert runner.snapshot(second).state is JobState.SUCCEEDED
    finally:
        runner.stop()

    assert store.verify().verified is True
    assert store.path().read_bytes() == PAYLOAD
    assert store.marker_path().is_file()
    assert store.partial_path().exists() is False
    assert service.artifacts.find_separation("src-round-trip") is not None


def test_install_bytes_diagnostic_uses_the_real_install_path(
    home: tuple[AppPaths, Path],
) -> None:
    paths, portable = home
    store = ModelStore(paths, spec=_spec(len(PAYLOAD), PAYLOAD_SHA256))

    status = store.install_bytes(PAYLOAD)

    assert status.verified is True
    assert store.path().read_bytes() == PAYLOAD
    assert store.path().is_relative_to(portable / "data" / "models")
    assert store.marker_path().is_file()
