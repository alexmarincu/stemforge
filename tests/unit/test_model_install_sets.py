"""The model install Job across a model's file set: per-file download and resume."""

from __future__ import annotations

import hashlib
import json
import logging
import urllib.error
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path

import pytest

from stemforge import errors
from stemforge.domain.cancellation import CancelToken
from stemforge.domain.models import JobKind, ModelConsent
from stemforge.errors import StemForgeError
from stemforge.jobs.job import JobContext
from stemforge.models import ModelSpec, ModelStore, ModelWeightFile
from stemforge.pipeline.model_job import ModelInstallJob
from stemforge.platform.paths import AppPaths

pytestmark = pytest.mark.unit

DRUMS = bytes(range(256)) * 8
BASS = bytes(reversed(range(256))) * 8
VOCALS = (b"vocals" * 512)[:2048]
OTHER = (b"other" * 384)[:1536]
LOG = logging.getLogger("test.model-install-sets")


def _file(filename: str, data: bytes, *, stem: str) -> ModelWeightFile:
    return ModelWeightFile(
        filename=filename,
        size_bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        download_url=f"https://example.invalid/{filename}",
        source_url=f"https://example.invalid/blob/{filename}",
        stem=stem,
    )


def _spec(files: tuple[ModelWeightFile, ...] | None = None) -> ModelSpec:
    return ModelSpec(
        name="htdemucs_ft",
        repo_id="example/HTDemucs-ft",
        revision="bag-revision",
        stems=("vocals", "drums", "bass", "other"),
        files=files
        if files is not None
        else (
            _file("drums.safetensors", DRUMS, stem="drums"),
            _file("bass.safetensors", BASS, stem="bass"),
            _file("vocals.safetensors", VOCALS, stem="vocals"),
            _file("other.safetensors", OTHER, stem="other"),
        ),
        licence="test",
        licence_notice="test",
    )


class _Response:
    def __init__(
        self,
        data: bytes,
        *,
        status: int = 200,
        chunk_size: int = 256,
        fail_after: int | None = None,
    ) -> None:
        self._data = data
        self._offset = 0
        self._chunk_size = chunk_size
        self._fail_after = fail_after
        self.status = status
        self.headers: Mapping[str, str] = {"Content-Length": str(len(data))}

    def read(self, size: int = -1, /) -> bytes:
        if self._fail_after is not None and self._offset >= self._fail_after:
            raise urllib.error.URLError(OSError("connection reset"))
        limit = self._chunk_size if size < 0 else min(size, self._chunk_size)
        if self._fail_after is not None:
            limit = min(limit, max(0, self._fail_after - self._offset))
        chunk = self._data[self._offset : self._offset + limit]
        self._offset += len(chunk)
        return chunk

    def close(self) -> None:
        pass


class _Transport:
    """URL-aware scripted transport."""

    def __init__(self, payloads: Mapping[str, bytes]) -> None:
        self._payloads = dict(payloads)
        self._outcomes: dict[str, list[object]] = {}
        self.requests: list[tuple[str, Mapping[str, str] | None]] = []

    def script(self, filename: str, outcome: object) -> None:
        self._outcomes.setdefault(filename, []).append(outcome)

    def __call__(self, url: str, headers: Mapping[str, str] | None = None) -> _Response:
        self.requests.append((url, headers))
        filename = url.rsplit("/", 1)[-1]
        outcomes = self._outcomes.get(filename)
        outcome = outcomes.pop(0) if outcomes else None
        if isinstance(outcome, BaseException):
            raise outcome
        if isinstance(outcome, _Response):
            return outcome
        payload = self._payloads[filename]
        start = 0
        if headers and (value := headers.get("Range")):
            start = int(value.removeprefix("bytes=").removesuffix("-"))
            return _Response(payload[start:], status=206)
        return _Response(payload)


def _context() -> tuple[JobContext, list[float]]:
    updates: list[float] = []

    def update(progress) -> None:
        updates.append(progress.fraction)

    return (
        JobContext(
            job_id="model-set-test",
            kind=JobKind.MODEL_INSTALL,
            cancel=CancelToken(),
            log=LOG,
            update=update,
        ),
        updates,
    )


def _consent() -> ModelConsent:
    return ModelConsent(version=1, acknowledged=True, accepted_at=datetime.now(UTC))


def _job(store: ModelStore, transport: Callable[..., _Response]) -> ModelInstallJob:
    return ModelInstallJob(store=store, consent=_consent(), transport=transport)


@pytest.fixture
def home(tmp_path: Path) -> AppPaths:
    return AppPaths.for_home(tmp_path / "home").ensure()


def test_install_downloads_every_file_and_records_every_hash(home: AppPaths) -> None:
    store = ModelStore(home, spec=_spec())
    transport = _Transport(
        {
            "drums.safetensors": DRUMS,
            "bass.safetensors": BASS,
            "vocals.safetensors": VOCALS,
            "other.safetensors": OTHER,
        }
    )
    ctx, updates = _context()

    result = _job(store, transport).run(ctx)

    assert result.downloaded is True
    assert result.status.verified is True
    assert len(result.status.files) == 4
    assert [url.rsplit("/", 1)[-1] for url, _ in transport.requests] == [
        "drums.safetensors",
        "bass.safetensors",
        "vocals.safetensors",
        "other.safetensors",
    ]
    assert all(headers is None for _, headers in transport.requests)
    marker = json.loads(store.marker_path().read_text(encoding="utf-8"))
    assert {item["filename"]: item["sha256"] for item in marker["files"]} == {
        "drums.safetensors": hashlib.sha256(DRUMS).hexdigest(),
        "bass.safetensors": hashlib.sha256(BASS).hexdigest(),
        "vocals.safetensors": hashlib.sha256(VOCALS).hexdigest(),
        "other.safetensors": hashlib.sha256(OTHER).hexdigest(),
    }
    assert updates == sorted(updates)
    assert updates[-1] == 1.0


def test_a_failed_file_keeps_its_partial_and_leaves_no_marker(home: AppPaths) -> None:
    store = ModelStore(home, spec=_spec())
    transport = _Transport(
        {
            "drums.safetensors": DRUMS,
            "bass.safetensors": BASS,
            "vocals.safetensors": VOCALS,
            "other.safetensors": OTHER,
        }
    )
    transport.script("bass.safetensors", _Response(BASS, fail_after=512))
    ctx, _ = _context()

    with pytest.raises(StemForgeError) as raised:
        _job(store, transport).run(ctx)

    assert raised.value.code == errors.SEPARATION_MODEL_DOWNLOAD_FAILED
    assert store.path("drums.safetensors").read_bytes() == DRUMS
    assert not store.path("bass.safetensors").exists()
    assert store.partial_path("bass.safetensors").stat().st_size == 512
    assert not store.marker_path().exists()


def test_a_retry_resumes_each_file_independently(home: AppPaths) -> None:
    store = ModelStore(home, spec=_spec())
    payloads = {
        "drums.safetensors": DRUMS,
        "bass.safetensors": BASS,
        "vocals.safetensors": VOCALS,
        "other.safetensors": OTHER,
    }
    first = _Transport(payloads)
    first.script("bass.safetensors", _Response(BASS, fail_after=512))
    ctx, _ = _context()
    with pytest.raises(StemForgeError):
        _job(store, first).run(ctx)

    second = _Transport(payloads)
    result = _job(store, second).run(ctx)

    assert result.status.verified is True
    assert store.path("drums.safetensors").read_bytes() == DRUMS
    assert store.path("bass.safetensors").read_bytes() == BASS
    assert store.path("vocals.safetensors").read_bytes() == VOCALS
    assert [url.rsplit("/", 1)[-1] for url, _ in second.requests] == [
        "bass.safetensors",
        "vocals.safetensors",
        "other.safetensors",
    ]
    assert second.requests[0][1] == {"Range": "bytes=512-"}


def test_a_complete_partial_is_promoted_without_the_network(home: AppPaths) -> None:
    store = ModelStore(home, spec=_spec())
    for file, data in (
        (store.spec.files[0], DRUMS),
        (store.spec.files[1], BASS),
        (store.spec.files[2], VOCALS),
        (store.spec.files[3], OTHER),
    ):
        partial = store.partial_path(file)
        partial.parent.mkdir(parents=True, exist_ok=True)
        partial.write_bytes(data)
    transport = _Transport({})
    ctx, _ = _context()

    result = _job(store, transport).run(ctx)

    assert result.status.verified is True
    assert transport.requests == []


def test_a_checksum_failure_on_the_last_file_leaves_no_marker(home: AppPaths) -> None:
    store = ModelStore(home, spec=_spec())
    payloads = {
        "drums.safetensors": DRUMS,
        "bass.safetensors": BASS,
        "vocals.safetensors": VOCALS,
        "other.safetensors": b"x" * len(OTHER),
    }
    transport = _Transport(payloads)
    ctx, _ = _context()

    with pytest.raises(StemForgeError) as raised:
        _job(store, transport).run(ctx)

    assert raised.value.code == errors.SEPARATION_MODEL_MISSING
    assert raised.value.detail == "reason=checksum"
    assert not store.marker_path().exists()
    assert store.path("drums.safetensors").exists()
    assert not store.path("other.safetensors").exists()
