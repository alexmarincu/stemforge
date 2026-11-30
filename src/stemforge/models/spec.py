"""The pinned model identity, read from the bundled ``models.lock.json``.

The lock file is the single record of what may be downloaded. It is read-only
package data: the weights themselves are never bundled, mirrored, or committed (ADR 0009).
A Separation model is a set of weight files, not one file, so every pin declares
the Stems the model produces and the file (or files) that produce them.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Final

from stemforge import errors
from stemforge.domain.roles import ALL_STEM_ROLES
from stemforge.errors import StemForgeError
from stemforge.platform import resources

MODEL_NAME: Final = "htdemucs"
PIN_SCHEMA: Final = 2

_SHA256_PATTERN: Final = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True, slots=True)
class ModelWeightFile:
    """One pinned weight file and, for a bag member, the Stem it produces."""

    filename: str
    size_bytes: int
    sha256: str
    download_url: str
    source_url: str
    stem: str | None = None

    def __post_init__(self) -> None:
        if (
            not self.filename
            or self.filename in {".", ".."}
            or Path(self.filename).name != self.filename
        ):
            raise ValueError("model filename must be a bare file name")
        if self.size_bytes <= 0:
            raise ValueError("model file size must be positive")
        if _SHA256_PATTERN.fullmatch(self.sha256) is None:
            raise ValueError("model sha256 must be 64 lowercase hex characters")
        if not self.download_url.startswith(("https://", "http://")):
            raise ValueError("model download_url must be an HTTP(S) URL")
        if not self.source_url.startswith(("https://", "http://")):
            raise ValueError("model source_url must be an HTTP(S) URL")
        if self.stem is not None and self.stem not in ALL_STEM_ROLES:
            raise ValueError(f"model file has an unknown designated stem: {self.stem!r}")


@dataclass(frozen=True, slots=True)
class ModelSpec:
    """One downloadable model: its Stem set, weight files, and licence notice.

    ``stems`` is the exact output vocabulary a Separation with this model
    produces. A one-file model is a one-member bag and may omit the file's
    designation; a multi-file bag must designate every declared Stem exactly once.
    """

    name: str
    repo_id: str
    revision: str
    stems: tuple[str, ...]
    files: tuple[ModelWeightFile, ...]
    licence: str
    licence_notice: str
    licence_notice_version: int = 1

    def __post_init__(self) -> None:
        if not self.name:
            raise ValueError("model name must not be empty")
        if not self.repo_id:
            raise ValueError("model repo_id must not be empty")
        if not self.revision:
            raise ValueError("model revision must not be empty")
        if not self.stems:
            raise ValueError("model stems must not be empty")
        if len(set(self.stems)) != len(self.stems):
            raise ValueError("model stems must not repeat")
        unknown = set(self.stems) - set(ALL_STEM_ROLES)
        if unknown:
            raise ValueError(f"model declares unknown stems: {sorted(unknown)}")
        if not self.files:
            raise ValueError("model must have at least one weight file")
        filenames = [item.filename for item in self.files]
        if len(set(filenames)) != len(filenames):
            raise ValueError("model has a duplicate weight filename")
        if len(self.files) > 1:
            designated = [item.stem for item in self.files]
            if any(stem is None for stem in designated):
                raise ValueError("every bag member must have a designated stem")
            if len(designated) != len(self.stems) or set(designated) != set(self.stems):
                raise ValueError(
                    "bag members' designated stems must exactly cover the model's declared stems"
                )
        elif self.files[0].stem is not None and self.files[0].stem not in self.stems:
            raise ValueError("the weight file designates a stem the model does not declare")
        if self.licence_notice_version < 1:
            raise ValueError("model licence notice version must be positive")

    @property
    def total_size_bytes(self) -> int:
        """The model's download footprint: the sum of its weight files."""
        return sum(item.size_bytes for item in self.files)

    @property
    def primary_file(self) -> ModelWeightFile:
        """The first pinned file; a single-file model has exactly this one."""
        return self.files[0]


def load_spec(name: str = MODEL_NAME, *, path: Path | None = None) -> ModelSpec:
    """Read one model record from a lock file (the bundled one by default)."""
    lock_path = resources.models_lock_path() if path is None else Path(path)
    models = _load_models(lock_path)
    record = models.get(name)
    if not isinstance(record, Mapping):
        raise StemForgeError(
            errors.SEPARATION_ENGINE_ERROR,
            "the bundled model pin has no record for this model",
            detail=f"{lock_path}: missing models.{name}",
            context={"path": str(lock_path), "model": name},
        )
    return _spec_from_record(lock_path, name, record)


def load_specs(*, path: Path | None = None) -> tuple[ModelSpec, ...]:
    """Read every model record in pin order (the bundled lock by default)."""
    lock_path = resources.models_lock_path() if path is None else Path(path)
    models = _load_models(lock_path)
    specs: list[ModelSpec] = []
    for name, record in models.items():
        if not isinstance(name, str) or not name or not isinstance(record, Mapping):
            raise _invalid(lock_path, str(name), "every model record must be an object")
        specs.append(_spec_from_record(lock_path, name, record))
    return tuple(specs)


def pinned_model_names(*, path: Path | None = None) -> frozenset[str]:
    """The model names a lock file pins, without validating every record."""
    lock_path = resources.models_lock_path() if path is None else Path(path)
    return frozenset(name for name in _load_models(lock_path) if isinstance(name, str) and name)


@lru_cache(maxsize=1)
def default_spec() -> ModelSpec:
    """The pinned ``htdemucs`` record, loaded once per process."""
    return load_spec()


def _load_models(lock_path: Path) -> Mapping[str, object]:
    try:
        payload: object = json.loads(lock_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise StemForgeError(
            errors.SEPARATION_ENGINE_ERROR,
            "the bundled model pin is unreadable",
            detail=f"{lock_path}: {type(exc).__name__}: {exc}",
            context={"path": str(lock_path)},
        ) from exc

    if not isinstance(payload, dict):
        raise _invalid(lock_path, "", "the pin is not a JSON object")
    schema = payload.get("schema")
    if schema != PIN_SCHEMA:
        raise _invalid(lock_path, "", f"unsupported pin schema {schema!r}")

    models = payload.get("models")
    if not isinstance(models, Mapping):
        raise _invalid(lock_path, "", "the pin has no models object")
    return models


def _spec_from_record(lock_path: Path, name: str, record: Mapping[str, object]) -> ModelSpec:
    try:
        return ModelSpec(
            name=name,
            repo_id=_required_str(record, "repo_id"),
            revision=_required_str(record, "revision"),
            stems=_stems(record),
            files=_files(record),
            licence=_required_str(record, "license"),
            licence_notice=_required_str(record, "licence_notice"),
            licence_notice_version=_required_int(record, "licence_notice_version"),
        )
    except ValueError as exc:
        raise _invalid(lock_path, name, str(exc)) from exc


def _files(record: Mapping[str, object]) -> tuple[ModelWeightFile, ...]:
    raw = record.get("files")
    if not isinstance(raw, list) or not raw:
        raise ValueError("files must be a non-empty list")
    files: list[ModelWeightFile] = []
    for item in raw:
        if not isinstance(item, Mapping):
            raise ValueError("every model file must be an object")
        stem = item.get("stem")
        if stem is not None and not isinstance(stem, str):
            raise ValueError("model file stem must be a string")
        files.append(
            ModelWeightFile(
                filename=_required_str(item, "filename"),
                size_bytes=_required_int(item, "size"),
                sha256=_required_str(item, "sha256"),
                download_url=_required_str(item, "download_url"),
                source_url=_required_str(item, "source_url"),
                stem=stem,
            )
        )
    return tuple(files)


def _stems(record: Mapping[str, object]) -> tuple[str, ...]:
    raw = record.get("stems")
    if not isinstance(raw, list) or not raw or not all(isinstance(item, str) for item in raw):
        raise ValueError("stems must be a non-empty list of names")
    return tuple(raw)


def _required_str(record: Mapping[str, object], key: str) -> str:
    value = record.get(key)
    if not isinstance(value, str) or not value:
        raise ValueError(f"{key} must be a non-empty string")
    return value


def _required_int(record: Mapping[str, object], key: str) -> int:
    value = record.get(key)
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError(f"{key} must be an integer")
    return value


def _invalid(lock_path: Path, name: str, detail: str) -> StemForgeError:
    return StemForgeError(
        errors.SEPARATION_ENGINE_ERROR,
        "the bundled model pin is invalid",
        detail=f"{lock_path}: {detail}",
        context={"path": str(lock_path), "model": name},
    )
