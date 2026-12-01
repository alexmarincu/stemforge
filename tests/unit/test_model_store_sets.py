"""The model store's per-model, multi-file verification and deletion rules."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path

import pytest

from stemforge.artifacts import estimate_model_install_bytes, free_space_requirement
from stemforge.models import ModelSpec, ModelStore, ModelWeightFile
from stemforge.platform.paths import AppPaths

pytestmark = pytest.mark.unit

DRUMS = b"drums-weights" * 64
BASS = b"bass-weights" * 80
OTHER = b"other-weights" * 96
VOCALS = b"vocals-weights" * 112
STANDARD = b"standard-weights" * 128
MIB = 1024 * 1024


def _file(filename: str, data: bytes, *, stem: str | None = None) -> ModelWeightFile:
    return ModelWeightFile(
        filename=filename,
        size_bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        download_url=f"https://example.invalid/{filename}",
        source_url=f"https://example.invalid/blob/{filename}",
        stem=stem,
    )


def _bag_spec() -> ModelSpec:
    return ModelSpec(
        name="htdemucs_ft",
        repo_id="example/HTDemucs-ft",
        revision="bag-revision",
        stems=("vocals", "drums", "bass", "other"),
        files=(
            _file("drums.safetensors", DRUMS, stem="drums"),
            _file("bass.safetensors", BASS, stem="bass"),
            _file("other.safetensors", OTHER, stem="other"),
            _file("vocals.safetensors", VOCALS, stem="vocals"),
        ),
        licence="test",
        licence_notice="test",
    )


def _standard_spec() -> ModelSpec:
    return ModelSpec(
        name="htdemucs",
        repo_id="example/HTDemucs",
        revision="standard-revision",
        stems=("vocals", "drums", "bass", "other"),
        files=(_file("standard.safetensors", STANDARD),),
        licence="test",
        licence_notice="test",
    )


def _bag_payload() -> Mapping[str, bytes]:
    return {
        "drums.safetensors": DRUMS,
        "bass.safetensors": BASS,
        "other.safetensors": OTHER,
        "vocals.safetensors": VOCALS,
    }


@pytest.fixture
def home(tmp_path: Path) -> AppPaths:
    return AppPaths.for_home(tmp_path / "home").ensure()


def test_install_bytes_writes_every_file_and_one_marker_with_every_hash(
    home: AppPaths,
) -> None:
    store = ModelStore(home, spec=_bag_spec())

    status = store.install_bytes(_bag_payload())

    assert status.verified is True
    assert status.installed is True
    assert status.total_size_bytes == len(DRUMS) + len(BASS) + len(OTHER) + len(VOCALS)
    assert [item.filename for item in status.files] == [
        "drums.safetensors",
        "bass.safetensors",
        "other.safetensors",
        "vocals.safetensors",
    ]
    marker = json.loads(store.marker_path().read_text(encoding="utf-8"))
    assert marker["model"] == "htdemucs_ft"
    assert marker["revision"] == "bag-revision"
    assert {item["filename"]: item["sha256"] for item in marker["files"]} == {
        "drums.safetensors": hashlib.sha256(DRUMS).hexdigest(),
        "bass.safetensors": hashlib.sha256(BASS).hexdigest(),
        "other.safetensors": hashlib.sha256(OTHER).hexdigest(),
        "vocals.safetensors": hashlib.sha256(VOCALS).hexdigest(),
    }


def test_a_status_matches_only_the_pin_whose_hashes_its_marker_records(
    home: AppPaths,
) -> None:
    store = ModelStore(home, spec=_bag_spec())
    status = store.install_bytes(_bag_payload())
    changed = replace(
        store.spec,
        files=(
            replace(store.spec.files[0], sha256="0" * 64),
            *store.spec.files[1:],
        ),
    )

    assert status.matches(store.spec) is True
    assert status.matches(changed) is False


def test_one_corrupt_bag_member_deletes_that_file_and_the_bag_marker_only(
    home: AppPaths,
) -> None:
    standard = ModelStore(home, spec=_standard_spec())
    standard.install_bytes(STANDARD)
    bag = ModelStore(home, spec=_bag_spec())
    bag.install_bytes(_bag_payload())

    bag.path(bag.spec.files[2]).write_bytes(b"tampered")

    status = bag.verify()

    assert status.verified is False
    assert status.reason == "checksum"
    assert not bag.path(bag.spec.files[2]).exists()
    assert not bag.marker_path().exists()
    assert bag.path(bag.spec.files[0]).exists()
    assert bag.path(bag.spec.files[1]).exists()
    assert bag.path(bag.spec.files[3]).exists()
    assert standard.verify().verified is True
    assert standard.path().read_bytes() == STANDARD


def test_verifying_standard_never_touches_the_bag_files(home: AppPaths) -> None:
    bag = ModelStore(home, spec=_bag_spec())
    bag.install_bytes(_bag_payload())
    standard = ModelStore(home, spec=_standard_spec())
    standard.install_bytes(STANDARD)
    bag.path(bag.spec.files[0]).write_bytes(b"tampered")

    assert standard.verify().verified is True

    assert bag.path(bag.spec.files[0]).read_bytes() == b"tampered"
    assert bag.marker_path().is_file()


def test_a_missing_member_leaves_the_model_uninstalled_without_deleting_the_rest(
    home: AppPaths,
) -> None:
    store = ModelStore(home, spec=_bag_spec())
    store.install_bytes(_bag_payload())
    store.path(store.spec.files[1]).unlink()

    cheap = store.status()

    assert cheap.installed is False
    assert cheap.reason == "absent"
    assert not store.marker_path().exists()
    assert store.path(store.spec.files[0]).exists()


def test_delete_is_per_model(home: AppPaths) -> None:
    standard = ModelStore(home, spec=_standard_spec())
    standard.install_bytes(STANDARD)
    bag = ModelStore(home, spec=_bag_spec())
    bag.install_bytes(_bag_payload())

    assert bag.delete() is True

    assert not bag.path(bag.spec.files[0]).exists()
    assert not bag.marker_path().exists()
    assert standard.verify().verified is True
    assert bag.delete() is False


def test_the_install_estimate_uses_the_model_file_total() -> None:
    standard = _standard_spec()
    bag = _bag_spec()

    assert estimate_model_install_bytes(standard) == 2 * len(STANDARD) + 256 * MIB
    assert estimate_model_install_bytes(bag) == (
        2 * (len(DRUMS) + len(BASS) + len(OTHER) + len(VOCALS)) + 256 * MIB
    )
    assert free_space_requirement(estimate_model_install_bytes(bag)) >= (2 * len(DRUMS) + 256 * MIB)
