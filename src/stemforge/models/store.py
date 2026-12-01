"""The durable model store: install, verify, and delete a model's weight files.

Layout::

    <data>/models/<model>/<filename>
    <data>/models/<model>/<filename>.partial
    <data>/models/installed/<model>.json

A model owns one directory and one marker. The marker appears only after every
file matched its pinned size and SHA-256, and it records every file's hash. The
store never bundles weights; ``verify`` re-hashes each file on every call because
every Separation requires a re-hash first. There is deliberately no cross-call
hash cache: a model set is cheap to hash against a multi-minute Job.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Final, cast

from stemforge import __version__, errors
from stemforge.domain.models import ModelConsent
from stemforge.errors import StemForgeError
from stemforge.models.spec import ModelSpec, ModelWeightFile, default_spec
from stemforge.platform.paths import AppPaths

__all__ = [
    "ModelConsent",
    "ModelFileStatus",
    "ModelSpec",
    "ModelStatus",
    "ModelStore",
    "default_spec",
    "sha256_file",
]

MODEL_DIRNAME: Final = "installed"
HASH_CHUNK_BYTES: Final = 1024 * 1024

STATUS_ABSENT: Final = "absent"
STATUS_CHECKSUM: Final = "checksum"


@dataclass(frozen=True, slots=True)
class ModelFileStatus:
    """One weight file's pinned identity and the bytes seen on disk."""

    filename: str
    stem: str | None
    path: Path
    expected_size_bytes: int
    expected_sha256: str
    size_bytes: int | None = None
    sha256: str | None = None


@dataclass(frozen=True, slots=True)
class ModelStatus:
    """The result of a cheap installation check or a full verification.

    ``installed`` comes from every file's size and the marker and is cheap enough
    for every UI render. ``verified`` means "every file was hashed during this
    call"; only :meth:`ModelStore.verify` (and the before-use seam) set it.
    ``path``, ``expected_size_bytes``, ``expected_sha256``, ``size_bytes``, and
    ``sha256`` describe the first file for callers that read one file at a time.
    """

    name: str
    path: Path
    expected_size_bytes: int
    expected_sha256: str
    installed: bool
    verified: bool
    reason: str | None = None
    size_bytes: int | None = None
    sha256: str | None = None
    verified_at: datetime | None = None
    files: tuple[ModelFileStatus, ...] = field(default_factory=tuple)

    @property
    def needs_download(self) -> bool:
        """Whether the UI should offer the download gate (``verify`` refines this)."""
        return not self.installed

    @property
    def total_size_bytes(self) -> int:
        """The bytes on disk across all files, or the pinned total before install."""
        return sum(
            item.size_bytes if item.size_bytes is not None else item.expected_size_bytes
            for item in self.files
        )

    def file_path(self, filename: str) -> Path:
        """The path of one file, or ``KeyError`` when the model does not pin it."""
        for item in self.files:
            if item.filename == filename:
                return item.path
        raise KeyError(filename)

    def matches(self, spec: ModelSpec) -> bool:
        """Whether the marker records every pinned file's SHA-256.

        A cheap status carries the recorded hashes for installed files and no
        hashes otherwise, so this is a marker check, never a re-read.
        """
        if not self.installed or len(self.files) != len(spec.files):
            return False
        recorded = {item.filename: item.sha256 for item in self.files}
        return all(recorded.get(item.filename) == item.sha256 for item in spec.files)


class ModelStore:
    """Owns one model's directory, marker, and per-file verification rules."""

    def __init__(self, paths: AppPaths, *, spec: ModelSpec | None = None) -> None:
        self._paths = paths
        self._spec = spec

    @property
    def paths(self) -> AppPaths:
        return self._paths

    @property
    def root(self) -> Path:
        """The durable model root (``<data>/models``, also ``HF_HOME``)."""
        return self._paths.models

    @property
    def spec(self) -> ModelSpec:
        if self._spec is None:
            self._spec = default_spec()
        return self._spec

    def path(self, file: ModelWeightFile | str | None = None) -> Path:
        """The final weights path for one file, the first file by default."""
        pinned = self._file(file)
        return self.root / self.spec.name / pinned.filename

    def partial_path(self, file: ModelWeightFile | str | None = None) -> Path:
        """The in-progress download path for one file; never the final name."""
        final = self.path(file)
        return final.with_name(f"{final.name}.partial")

    def marker_path(self) -> Path:
        """The ``installed/<model>.json`` verification marker."""
        return self.root / MODEL_DIRNAME / f"{self.spec.name}.json"

    def is_installed(self) -> bool:
        """Cheap check: every file exists at its pinned size and the marker matches."""
        for file in self.spec.files:
            try:
                size = self.path(file).stat().st_size
            except OSError:
                return False
            if size != file.size_bytes:
                return False
        marker = self._read_marker()
        return marker is not None and _marker_matches(marker, self.spec)

    def status(self) -> ModelStatus:
        """A cheap status for UI state; ``verified`` is only set by ``verify``."""
        records: list[ModelFileStatus] = []
        for file in self.spec.files:
            try:
                size = self.path(file).stat().st_size
            except OSError:
                self._remove_marker()
                return self._status(installed=False, verified=False, reason=STATUS_ABSENT)
            if size != file.size_bytes:
                self._remove_marker()
                return self._status(installed=False, verified=False, reason=STATUS_ABSENT)
            records.append(
                ModelFileStatus(
                    filename=file.filename,
                    stem=file.stem,
                    path=self.path(file),
                    expected_size_bytes=file.size_bytes,
                    expected_sha256=file.sha256,
                    size_bytes=size,
                )
            )
        marker = self._read_marker()
        if marker is None or not _marker_matches(marker, self.spec):
            return self._status(installed=False, verified=False, reason=STATUS_ABSENT)
        recorded = _recorded_hashes(marker)
        if not recorded and len(self.spec.files) == 1:
            legacy = marker.get("sha256")
            if isinstance(legacy, str):
                recorded = {self.spec.files[0].filename: legacy}
        records = [
            ModelFileStatus(
                filename=item.filename,
                stem=item.stem,
                path=item.path,
                expected_size_bytes=item.expected_size_bytes,
                expected_sha256=item.expected_sha256,
                size_bytes=item.size_bytes,
                sha256=recorded.get(item.filename),
            )
            for item in records
        ]
        return self._status(
            installed=True,
            verified=False,
            records=tuple(records),
            verified_at=_parse_timestamp(marker.get("verified_at")),
        )

    def verify(self) -> ModelStatus:
        """Re-hash every file and repair the marker; discard a mismatch.

        A missing file removes the marker and reports ``absent``. A size or
        SHA-256 mismatch deletes that file and the marker so the UI can offer a
        fresh download, leaving the model's other files untouched. Verifying one
        model never opens another model's files.
        """
        records: list[ModelFileStatus] = []
        for file in self.spec.files:
            target = self.path(file)
            try:
                stat = target.stat()
            except FileNotFoundError:
                self._remove_marker()
                return self._status(
                    installed=False,
                    verified=False,
                    reason=STATUS_ABSENT,
                    records=tuple(records),
                )
            except OSError as exc:
                raise self._read_error(target, exc) from exc

            if stat.st_size != file.size_bytes:
                self._discard_file(file)
                records.append(_seen_file(file, self.path(file), size=stat.st_size))
                return self._status(
                    installed=False,
                    verified=False,
                    reason=STATUS_CHECKSUM,
                    records=tuple(records),
                    size_bytes=stat.st_size,
                )

            try:
                digest = sha256_file(target)
            except OSError as exc:
                raise self._read_error(target, exc) from exc

            if digest != file.sha256:
                self._discard_file(file)
                records.append(_seen_file(file, self.path(file), size=stat.st_size, sha256=digest))
                return self._status(
                    installed=False,
                    verified=False,
                    reason=STATUS_CHECKSUM,
                    records=tuple(records),
                    size_bytes=stat.st_size,
                    sha256=digest,
                )
            records.append(
                ModelFileStatus(
                    filename=file.filename,
                    stem=file.stem,
                    path=target,
                    expected_size_bytes=file.size_bytes,
                    expected_sha256=file.sha256,
                    size_bytes=stat.st_size,
                    sha256=digest,
                )
            )

        verified_at = datetime.now(UTC)
        self._write_marker(tuple(records), verified_at=verified_at)
        return self._status(
            installed=True,
            verified=True,
            records=tuple(records),
            verified_at=verified_at,
        )

    def require_verified(self) -> ModelStatus:
        """Return a verified status or raise ``separation.model_missing``."""
        status = self.verify()
        if status.verified:
            return status
        reason = status.reason or STATUS_ABSENT
        message = (
            f"the cached {self.spec.name} model failed verification"
            if reason == STATUS_CHECKSUM
            else f"the {self.spec.name} model is not installed"
        )
        raise StemForgeError(
            errors.SEPARATION_MODEL_MISSING,
            message,
            detail=f"reason={reason}",
            context={
                "model": self.spec.name,
                "path": str(status.path),
                "reason": reason,
                "expected_size": self.spec.total_size_bytes,
                "actual_size": status.size_bytes,
            },
        )

    def delete(self) -> bool:
        """Delete every weights file, partial download, and the marker."""
        removed = False
        for file in self.spec.files:
            for target in (self.path(file), self.partial_path(file)):
                try:
                    target.unlink()
                except FileNotFoundError:
                    continue
                except OSError as exc:
                    raise self._write_error(target, exc, "delete the cached model") from exc
                removed = True
        try:
            self.marker_path().unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            raise self._write_error(self.marker_path(), exc, "delete the cached model") from exc
        else:
            removed = True
        return removed

    def discard_partial(self, file: ModelWeightFile | str | None = None) -> None:
        """Best-effort removal of a failed or cancelled download."""
        try:
            self.partial_path(file).unlink()
        except FileNotFoundError:
            pass
        except OSError:
            pass

    def install_bytes(self, data: bytes | Mapping[str, bytes]) -> ModelStatus:
        """Diagnostic install path: write known bytes through the real checks.

        This is used by tests and diagnostics, never by the download Job. A bad
        size or hash leaves no weights, partial, or marker.
        """
        contents = self._contents(data)
        for file, payload in zip(self.spec.files, contents, strict=True):
            digest = hashlib.sha256(payload).hexdigest()
            if len(payload) != file.size_bytes or digest != file.sha256:
                self.discard_partial(file)
                raise self._checksum_error(filename=file.filename, size=len(payload), sha256=digest)
        for file, payload in zip(self.spec.files, contents, strict=True):
            partial = self.partial_path(file)
            try:
                partial.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                partial.write_bytes(payload)
                partial.chmod(0o600)
            except OSError as exc:
                self.discard_partial(file)
                raise self._write_error(partial, exc, "write the model download") from exc
            digest = hashlib.sha256(payload).hexdigest()
            self.promote_verified_partial(file, size=len(payload), sha256=digest)
        return self.finalise_verified()

    def promote_verified_partial(
        self,
        file: ModelWeightFile | str | None = None,
        *,
        size: int,
        sha256: str,
    ) -> None:
        """Promote one fully streamed file after checking its pins.

        The rename is the only commit point for that file. The model marker is
        written separately by :meth:`finalise_verified` after every file exists,
        so a crash between two files leaves no marker and the finished files can
        be re-verified or skipped on the retry.
        """
        pinned = self._file(file)
        if size != pinned.size_bytes or sha256.lower() != pinned.sha256:
            self._discard_file(pinned)
            raise self._checksum_error(filename=pinned.filename, size=size, sha256=sha256)

        partial = self.partial_path(pinned)
        target = self.path(pinned)
        try:
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.replace(partial, target)
            target.chmod(0o600)
        except OSError as exc:
            self._discard_file(pinned)
            raise self._write_error(target, exc, "install the model") from exc

    def finalise_verified(self) -> ModelStatus:
        """Verify every promoted file and write the one model marker.

        Called only after every file has been promoted. The marker records each
        file's hash, so a later cheap status can report the model as installed
        without trusting a partially written set.
        """
        status = self.verify()
        if not status.verified:
            reason = status.reason or STATUS_ABSENT
            if reason == STATUS_CHECKSUM:
                raise self._checksum_error(
                    filename=status.files[-1].filename if status.files else "",
                    size=status.size_bytes,
                    sha256=status.sha256,
                )
            raise StemForgeError(
                errors.SEPARATION_MODEL_MISSING,
                "the downloaded model set is incomplete",
                retryable=True,
                detail=f"reason={reason}",
                context={"model": self.spec.name, "reason": reason},
            )
        return status

    # -- internals ----------------------------------------------------------

    def _file(self, file: ModelWeightFile | str | None) -> ModelWeightFile:
        if file is None:
            return self.spec.primary_file
        if isinstance(file, str):
            for pinned in self.spec.files:
                if pinned.filename == file:
                    return pinned
            raise KeyError(file)
        return file

    def _contents(self, data: bytes | Mapping[str, bytes]) -> tuple[bytes, ...]:
        if isinstance(data, bytes):
            if len(self.spec.files) != 1:
                raise ValueError("bytes are only valid for a one-file model")
            return (data,)
        expected = [file.filename for file in self.spec.files]
        if set(data) != set(expected):
            raise ValueError("install data must cover exactly the pinned filenames")
        return tuple(data[filename] for filename in expected)

    def _status(
        self,
        *,
        installed: bool,
        verified: bool,
        reason: str | None = None,
        records: tuple[ModelFileStatus, ...] = (),
        size_bytes: int | None = None,
        sha256: str | None = None,
        verified_at: datetime | None = None,
    ) -> ModelStatus:
        first = self.spec.primary_file
        return ModelStatus(
            name=self.spec.name,
            path=self.path(first),
            expected_size_bytes=first.size_bytes,
            expected_sha256=first.sha256,
            installed=installed,
            verified=verified,
            reason=reason,
            size_bytes=size_bytes,
            sha256=sha256 if sha256 is not None else (records[0].sha256 if records else None),
            verified_at=verified_at,
            files=records,
        )

    def _checksum_error(
        self, *, filename: str, size: int | None, sha256: str | None
    ) -> StemForgeError:
        return StemForgeError(
            errors.SEPARATION_MODEL_MISSING,
            "the downloaded model did not match its pinned checksum",
            detail=f"reason={STATUS_CHECKSUM}",
            context={
                "model": self.spec.name,
                "filename": filename,
                "expected_size": self.spec.total_size_bytes,
                "actual_size": size,
                "actual_sha256": sha256,
            },
        )

    def _read_error(self, path: Path, exc: OSError) -> StemForgeError:
        return StemForgeError(
            errors.SEPARATION_ENGINE_ERROR,
            "the cached model could not be read",
            retryable=True,
            detail=f"{type(exc).__name__}: {exc}",
            context={"path": str(path), "errno": exc.errno},
        )

    def _write_error(self, path: Path, exc: OSError, action: str) -> StemForgeError:
        if exc.errno == errno.ENOSPC:
            code = errors.STORAGE_DISK_FULL
        elif exc.errno in (errno.EACCES, errno.EPERM, errno.EROFS):
            code = errors.STORAGE_PERMISSION_DENIED
        else:
            code = errors.SEPARATION_ENGINE_ERROR
        return StemForgeError(
            code,
            f"could not {action}",
            retryable=True,
            detail=f"{type(exc).__name__}: {exc}",
            context={"path": str(path), "errno": exc.errno},
        )

    def _discard_file(self, file: ModelWeightFile) -> None:
        """Remove one bad file and its partial, then distrust the model marker."""
        for target in (self.path(file), self.partial_path(file)):
            try:
                target.unlink()
            except FileNotFoundError:
                pass
            except OSError:
                pass
        self._remove_marker()

    def _remove_marker(self) -> None:
        try:
            self.marker_path().unlink()
        except FileNotFoundError:
            pass
        except OSError:
            pass

    def _read_marker(self) -> Mapping[str, object] | None:
        try:
            payload: object = json.loads(self.marker_path().read_text(encoding="utf-8"))
        except OSError, ValueError:
            return None
        if not isinstance(payload, dict):
            return None
        return cast("Mapping[str, object]", payload)

    def _write_marker(self, records: tuple[ModelFileStatus, ...], *, verified_at: datetime) -> None:
        marker = self.marker_path()
        first = self.spec.primary_file
        payload = {
            "model": self.spec.name,
            "revision": self.spec.revision,
            # The single-file fields keep a one-file marker reader working;
            # ``files`` is the contract every current verification reads.
            "filename": first.filename,
            "sha256": records[0].sha256 if records else first.sha256,
            "size": records[0].size_bytes if records else first.size_bytes,
            "files": [
                {
                    "filename": item.filename,
                    "size": item.size_bytes,
                    "sha256": item.sha256,
                    "stem": item.stem,
                }
                for item in records
            ],
            "verified_at": verified_at.isoformat(),
            "app_version": __version__,
        }
        data = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
        try:
            marker.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            descriptor, temp_name = tempfile.mkstemp(
                prefix=f".{marker.name}.", suffix=".tmp", dir=marker.parent
            )
            temp_path = Path(temp_name)
            try:
                with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                    handle.write(data)
                    handle.flush()
                    os.fsync(handle.fileno())
                temp_path.chmod(0o600)
                os.replace(temp_path, marker)
            except BaseException:
                temp_path.unlink(missing_ok=True)
                raise
        except OSError as exc:
            raise self._write_error(marker, exc, "write the model marker") from exc


def _seen_file(
    file: ModelWeightFile, path: Path, *, size: int | None, sha256: str | None = None
) -> ModelFileStatus:
    return ModelFileStatus(
        filename=file.filename,
        stem=file.stem,
        path=path,
        expected_size_bytes=file.size_bytes,
        expected_sha256=file.sha256,
        size_bytes=size,
        sha256=sha256,
    )


def sha256_file(path: Path) -> str:
    """Hash a file in 1 MiB chunks."""
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(HASH_CHUNK_BYTES), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _recorded_hashes(marker: Mapping[str, object]) -> dict[str, str]:
    raw = marker.get("files")
    if not isinstance(raw, list):
        return {}
    recorded: dict[str, str] = {}
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        filename = item.get("filename")
        digest = item.get("sha256")
        if isinstance(filename, str) and isinstance(digest, str):
            recorded[filename] = digest
    return recorded


def _marker_matches(marker: Mapping[str, object], spec: ModelSpec) -> bool:
    if marker.get("model") != spec.name or marker.get("revision") != spec.revision:
        return False
    raw = marker.get("files")
    if isinstance(raw, list):
        recorded = {
            item.get("filename"): (item.get("size"), item.get("sha256"))
            for item in raw
            if isinstance(item, Mapping)
        }
        expected = {item.filename: (item.size_bytes, item.sha256) for item in spec.files}
        return recorded == expected
    # A one-file model accepts a marker carrying only the single file's fields;
    # ``verify`` rewrites it in the set shape on the next Separation.
    if len(spec.files) != 1:
        return False
    only = spec.primary_file
    return (
        marker.get("filename") == only.filename
        and marker.get("sha256") == only.sha256
        and marker.get("size") == only.size_bytes
    )


def _parse_timestamp(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None
