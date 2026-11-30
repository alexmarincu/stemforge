"""The bundled model pin: schema 2, model sets, and their validation."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from stemforge import errors
from stemforge.errors import StemForgeError
from stemforge.models import (
    ModelCatalog,
    ModelSpec,
    ModelWeightFile,
    default_spec,
    load_spec,
    load_specs,
    pinned_model_names,
)
from stemforge.platform import resources
from stemforge.platform.paths import AppPaths

pytestmark = pytest.mark.unit


def _file(
    filename: str,
    *,
    stem: str | None = None,
    sha256: str = "a" * 64,
    size: int = 10,
) -> ModelWeightFile:
    return ModelWeightFile(
        filename=filename,
        size_bytes=size,
        sha256=sha256,
        download_url=f"https://example.invalid/{filename}",
        source_url=f"https://example.invalid/blob/{filename}",
        stem=stem,
    )


def _spec(
    *,
    stems: tuple[str, ...] = ("vocals", "drums", "bass", "other"),
    files: tuple[ModelWeightFile, ...] | None = None,
) -> ModelSpec:
    return ModelSpec(
        name="htdemucs_test",
        repo_id="example/repo",
        revision="revision",
        stems=stems,
        files=files if files is not None else (_file("one.safetensors"),),
        licence="test",
        licence_notice="test",
    )


def test_the_bundled_pin_is_schema_two_with_three_models() -> None:
    payload = json.loads(resources.models_lock_path().read_text(encoding="utf-8"))

    assert payload["schema"] == 2
    assert set(payload["models"]) == {"htdemucs", "htdemucs_ft", "htdemucs_6s"}


def test_each_pinned_model_declares_its_stems_and_weight_files() -> None:
    standard = load_spec("htdemucs")
    fine_tuned = load_spec("htdemucs_ft")
    six_stems = load_spec("htdemucs_6s")

    assert standard.stems == ("vocals", "drums", "bass", "other")
    assert [(item.filename, item.stem) for item in standard.files] == [
        ("955717e8.safetensors", None)
    ]
    assert standard.total_size_bytes == 84_025_440

    assert fine_tuned.stems == ("vocals", "drums", "bass", "other")
    assert [(item.filename, item.stem) for item in fine_tuned.files] == [
        ("f7e0c4bc.safetensors", "drums"),
        ("d12395a8.safetensors", "bass"),
        ("92cfc3b6.safetensors", "other"),
        ("04573f0d.safetensors", "vocals"),
    ]
    assert fine_tuned.total_size_bytes == 4 * 84_025_440
    assert {item.sha256 for item in fine_tuned.files} == {
        "2c85ab3c62dd6edd8e0b965e38b16fd1cdde357cc25de6b6bc9ce7c83f60925f",
        "5b01a97567ae9a3178a6236fb520251045c03eb8834bc8c24a4eec11d6c8fb56",
        "a241863551f30d01c42bd7b97da40839922ead3acb0f1fcab25682f55b4eeb59",
        "68854b0d7c2b3274723b5761f6fd9f5aec5f1bcd3f0de7c1669546fdb7871b7c",
    }

    assert six_stems.stems == (
        "vocals",
        "drums",
        "bass",
        "other",
        "guitar",
        "piano",
    )
    assert [(item.filename, item.stem) for item in six_stems.files] == [
        ("5c90dfd2.safetensors", None)
    ]
    assert six_stems.total_size_bytes == 54_885_744


def test_the_catalog_reads_every_pinned_model_in_pin_order(tmp_path: Path) -> None:
    specs = load_specs()

    assert [spec.name for spec in specs] == ["htdemucs", "htdemucs_ft", "htdemucs_6s"]
    assert pinned_model_names() == {"htdemucs", "htdemucs_ft", "htdemucs_6s"}
    catalog = ModelCatalog(AppPaths.for_home(tmp_path / "home").ensure())
    assert catalog.names == ("htdemucs", "htdemucs_ft", "htdemucs_6s")
    assert catalog.default_name == "htdemucs"


def test_standard_is_still_the_default_and_keeps_its_pinned_identity() -> None:
    spec = default_spec()

    assert spec.name == "htdemucs"
    assert spec.revision == "cbc8a9b1a87023b7fd74e7b3412e6321c0eab003"
    assert spec.files[0].filename == "955717e8.safetensors"
    assert spec.files[0].size_bytes == 84_025_440
    assert spec.files[0].sha256 == (
        "d9fa14133cfcc034a6758923bb3a8ca9f8dfd0b582134643bbf83f72c17576dd"
    )


def test_a_single_file_model_may_omit_the_stem_designation() -> None:
    spec = _spec(stems=("vocals", "drums", "bass", "other", "guitar", "piano"))

    assert spec.files[0].stem is None


def test_a_bag_must_designate_every_declared_stem_exactly_once() -> None:
    spec = _spec(
        files=(
            _file("drums.safetensors", stem="drums"),
            _file("bass.safetensors", stem="bass"),
            _file("other.safetensors", stem="other"),
            _file("vocals.safetensors", stem="vocals"),
        )
    )

    assert [item.stem for item in spec.files] == ["drums", "bass", "other", "vocals"]


def test_duplicate_filenames_are_rejected() -> None:
    with pytest.raises(ValueError, match="duplicate"):
        _spec(
            files=(
                _file("same.safetensors", stem="drums"),
                _file("same.safetensors", stem="bass"),
            )
        )


def test_a_designation_that_does_not_cover_the_declared_stems_is_rejected() -> None:
    with pytest.raises(ValueError, match="designated"):
        _spec(
            files=(
                _file("drums.safetensors", stem="drums"),
                _file("bass.safetensors", stem="bass"),
                _file("other.safetensors", stem="other"),
                _file("other-again.safetensors", stem="other"),
            )
        )


def test_a_designation_outside_the_declared_stems_is_rejected() -> None:
    with pytest.raises(ValueError, match="designated"):
        _spec(
            stems=("vocals", "drums"),
            files=(
                _file("drums.safetensors", stem="drums"),
                _file("piano.safetensors", stem="piano"),
            ),
        )


def test_a_fifth_file_for_a_four_stem_bag_is_rejected() -> None:
    with pytest.raises(ValueError, match="designated"):
        _spec(
            files=(
                _file("drums.safetensors", stem="drums"),
                _file("bass.safetensors", stem="bass"),
                _file("other.safetensors", stem="other"),
                _file("vocals.safetensors", stem="vocals"),
                _file("vocals-again.safetensors", stem="vocals"),
            )
        )


def test_a_bag_member_without_a_designation_is_rejected() -> None:
    with pytest.raises(ValueError, match="designated"):
        _spec(
            files=(
                _file("drums.safetensors", stem="drums"),
                _file("bass.safetensors", stem="bass"),
                _file("other.safetensors", stem="other"),
                _file("vocals.safetensors"),
            )
        )


def test_a_bad_hash_is_rejected() -> None:
    with pytest.raises(ValueError, match="sha256"):
        _file("weights.safetensors", sha256="not-a-hash")


def test_an_unknown_model_name_is_a_coded_pin_error() -> None:
    with pytest.raises(StemForgeError) as raised:
        load_spec("htdemucs_missing")

    assert raised.value.code == errors.SEPARATION_ENGINE_ERROR
