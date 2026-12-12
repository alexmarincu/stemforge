"""Headless tests for Settings' read-only Separation models inventory.

Every pinned model appears once, in pin order, with its user-facing label, Stem
count, decimal size, and installed state, plus the installed and all-pin totals.
The harness uses tiny test specs, so installing a model writes a few bytes under
``tmp_path`` and never reaches the network.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from pathlib import Path

import pytest
from settings_about_harness import Harness, only_element, open_page, open_settings

from stemforge import i18n
from stemforge.models import ModelSpec, ModelWeightFile

pytestmark = pytest.mark.ui

FOUR_STEMS = ("vocals", "drums", "bass", "other")
SIX_STEMS = (*FOUR_STEMS, "guitar", "piano")

STANDARD_PAYLOAD = b"standard" * 125_000
FINE_TUNED_PAYLOAD = b"fine" * 1_000_000
SIX_STEMS_PAYLOAD = b"si" * 1_000_000


def _tiny_spec(
    name: str,
    *,
    payload: bytes,
    stems: tuple[str, ...],
) -> ModelSpec:
    digest = hashlib.sha256(payload).hexdigest()
    filename = f"{name}.safetensors"
    return ModelSpec(
        name=name,
        repo_id=f"example/{name}",
        revision=f"{name}-revision",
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


def _tiny_specs() -> tuple[ModelSpec, ...]:
    return (
        _tiny_spec("htdemucs", payload=STANDARD_PAYLOAD, stems=FOUR_STEMS),
        _tiny_spec("htdemucs_ft", payload=FINE_TUNED_PAYLOAD, stems=FOUR_STEMS),
        _tiny_spec("htdemucs_6s", payload=SIX_STEMS_PAYLOAD, stems=SIX_STEMS),
    )


@pytest.fixture
def harness(tmp_path: Path) -> Iterator[Harness]:
    item = Harness(root=tmp_path, model_specs=_tiny_specs())
    item.runner.start()
    try:
        yield item
    finally:
        item.runner.stop(timeout=10)


def _dialog_children(user) -> list:
    return list(only_element(user, "settings-dialog").default_slot.children)


def _section_titles(user) -> list[str]:
    return [child.text for child in _dialog_children(user) if "sf-card-title" in set(child.classes)]


def _setting_rows(user) -> list:
    return [child for child in _dialog_children(user) if "sf-setting-row" in set(child.classes)]


def _row_label(user, name: str) -> str:
    row = only_element(user, f"settings-model-{name}")
    main = next(
        child for child in row.default_slot.children if "sf-setting-main" in set(child.classes)
    )
    return next(
        child.text
        for child in main.default_slot.children
        if "sf-setting-label" in set(child.classes)
    )


def _assert_row_has_no_action(user, name: str) -> None:
    row = only_element(user, f"settings-model-{name}")
    assert [set(child.classes) for child in row.default_slot.children] == [{"sf-setting-main"}]
    offenders = [
        descendant
        for descendant in row.descendants()
        if {"q-btn", "q-select", "q-switch", "sf-model-choice", "is-active"}
        & set(descendant.classes)
    ]
    assert offenders == []


def _row_positions(user, names: tuple[str, ...]) -> list[int]:
    rows = _setting_rows(user)
    positions: list[int] = []
    for name in names:
        row = only_element(user, f"settings-model-{name}")
        positions.append(next(index for index, candidate in enumerate(rows) if candidate is row))
    return positions


async def test_settings_lists_each_pinned_model_with_its_label_size_and_state(
    harness: Harness,
) -> None:
    harness.catalog.store("htdemucs").install_bytes(STANDARD_PAYLOAD)

    async for user, _workspace_page in open_page(harness):
        await open_settings(user)

        titles = _section_titles(user)
        assert titles.index(i18n.t("settings.separation_models.section")) == (
            titles.index(i18n.t("settings.storage")) + 1
        )
        assert titles.index(i18n.t("settings.separation_models.section")) < titles.index(
            i18n.t("settings.behaviour")
        )

        expected = (
            ("htdemucs", "Standard", "4 stems · 1 MB · Installed"),
            ("htdemucs_ft", "Fine-tuned", "4 stems · 4 MB · Not installed"),
            ("htdemucs_6s", "Six stems", "6 stems · 2 MB · Not installed"),
        )
        for name, label, state in expected:
            assert _row_label(user, name) == label
            status = only_element(user, f"settings-model-{name}-status")
            assert status.text == state
            assert "sf-fineprint" in set(status.classes)
            _assert_row_has_no_action(user, name)

        positions = _row_positions(user, tuple(name for name, _, _ in expected))
        assert positions == list(range(positions[0], positions[0] + len(expected)))

        await user.should_not_see("Download")
        await user.should_not_see("Remove weights")


async def test_the_total_sums_installed_pins_and_every_pin(harness: Harness) -> None:
    harness.catalog.store("htdemucs").install_bytes(STANDARD_PAYLOAD)
    harness.catalog.store("htdemucs_6s").install_bytes(SIX_STEMS_PAYLOAD)

    async for user, _workspace_page in open_page(harness):
        await open_settings(user)

        children = _dialog_children(user)
        title_index = next(
            index
            for index, child in enumerate(children)
            if "sf-card-title" in set(child.classes)
            and child.text == i18n.t("settings.separation_models.section")
        )
        total = only_element(user, "settings-model-weights-total")
        assert total.text == "Model weights: 3 MB installed · 7 MB for all models"
        assert children.index(total) == title_index + 1


async def test_zero_installed_pins_show_a_zero_installed_figure(harness: Harness) -> None:
    async for user, _workspace_page in open_page(harness):
        await open_settings(user)

        assert only_element(user, "settings-model-weights-total").text == (
            "Model weights: 0 MB installed · 7 MB for all models"
        )
        for name in ("htdemucs", "htdemucs_ft", "htdemucs_6s"):
            assert only_element(user, f"settings-model-{name}-status").text.endswith(
                "Not installed"
            )


async def test_the_inventory_renders_in_romanian(harness: Harness) -> None:
    assert i18n.set_language("ro", system_locale="ro_RO.UTF-8") == "ro"
    harness.catalog.store("htdemucs").install_bytes(STANDARD_PAYLOAD)

    async for user, _workspace_page in open_page(harness):
        await open_settings(user)

        assert i18n.t("settings.separation_models.section") in _section_titles(user)
        assert only_element(user, "settings-model-weights-total").text == (
            "Ponderi de model: 1 MB instalate · 7 MB pentru toate modelele"
        )
        expected = {
            "htdemucs": "4 stemuri · 1 MB · Instalat",
            "htdemucs_ft": "4 stemuri · 4 MB · Neinstalat",
            "htdemucs_6s": "6 stemuri · 2 MB · Neinstalat",
        }
        for name, state in expected.items():
            assert only_element(user, f"settings-model-{name}-status").text == state
