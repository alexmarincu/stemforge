"""Reusable tiny model pins and a scripted download transport for UI tests.

The pins carry real sizes, SHA-256 digests, and licence-notice versions, so a
test can install a model through the real Model install Job while writing only
a few bytes under ``tmp_path``. The transport keeps every response in memory, so
no test reaches the network.
"""

from __future__ import annotations

import hashlib
import threading
from collections.abc import Mapping

from stemforge.models import ModelSpec, ModelWeightFile

FOUR_STEMS = ("vocals", "drums", "bass", "other")
SIX_STEMS = (*FOUR_STEMS, "guitar", "piano")

STANDARD_PAYLOAD = b"standard" * 125_000
FINE_TUNED_PAYLOAD = b"fine" * 1_000_000
SIX_STEMS_PAYLOAD = b"si" * 1_000_000


def tiny_spec(
    name: str,
    *,
    payload: bytes,
    stems: tuple[str, ...],
    revision: str | None = None,
    filename: str | None = None,
) -> ModelSpec:
    """One pinned model whose single weight file is ``payload`` in memory."""
    digest = hashlib.sha256(payload).hexdigest()
    filename = filename or f"{name}.safetensors"
    return ModelSpec(
        name=name,
        repo_id=f"example/{name}",
        revision=revision or f"{name}-revision",
        stems=stems,
        files=(
            ModelWeightFile(
                filename=filename,
                size_bytes=len(payload),
                sha256=digest,
                download_url=f"https://example.invalid/models/{filename}",
                source_url=f"https://example.invalid/models/{filename}",
            ),
        ),
        licence="test licence",
        licence_notice="test notice",
        licence_notice_version=1,
    )


def tiny_specs() -> tuple[ModelSpec, ...]:
    """The three pinned models at test sizes, in pin order."""
    return (
        tiny_spec("htdemucs", payload=STANDARD_PAYLOAD, stems=FOUR_STEMS),
        tiny_spec("htdemucs_ft", payload=FINE_TUNED_PAYLOAD, stems=FOUR_STEMS),
        tiny_spec("htdemucs_6s", payload=SIX_STEMS_PAYLOAD, stems=SIX_STEMS),
    )


class MemoryResponse:
    """A binary response backed by bytes in memory, optionally gated."""

    def __init__(
        self,
        data: bytes,
        *,
        gate: threading.Event | None = None,
        chunk_size: int = 1024,
        gate_after: int = 1,
    ) -> None:
        self._data = data
        self._offset = 0
        self._chunk_size = chunk_size
        self._gate = gate
        self._gate_after = gate_after
        self._reads = 0
        self.read_started = threading.Event()
        self.blocked = threading.Event()
        self.headers: Mapping[str, str] = {"Content-Length": str(len(data))}
        self.status = 200
        self.closed = False

    def read(self, size: int = -1, /) -> bytes:
        self._reads += 1
        if self._reads == 1:
            self.read_started.set()
        if self._reads == self._gate_after and self._gate is not None:
            self.blocked.set()
            self._gate.wait(timeout=10)
        limit = self._chunk_size if size < 0 else min(size, self._chunk_size)
        chunk = self._data[self._offset : self._offset + limit]
        self._offset += len(chunk)
        return chunk

    def close(self) -> None:
        self.closed = True


class ScriptedTransport:
    """A callable transport returning scripted responses or raising errors."""

    def __init__(self, outcomes: list[object]) -> None:
        self.outcomes = outcomes
        self.calls = 0

    def __call__(self, url: str, headers: Mapping[str, str] | None = None) -> MemoryResponse:
        assert url
        del headers
        self.calls += 1
        outcome = self.outcomes[min(self.calls, len(self.outcomes)) - 1]
        if isinstance(outcome, BaseException):
            raise outcome
        assert isinstance(outcome, MemoryResponse)
        return outcome
