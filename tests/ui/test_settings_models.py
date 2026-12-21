"""Headless tests for Settings' Separation models inventory and model actions.

Every pinned model appears once, in pin order, with its user-facing label, Stem
count, decimal size, and installed state, plus the installed and all-pin totals.
An absent model offers Download through the shared model-consent notice; an
installed model offers Remove weights through a confirmation over Settings. The
harness uses tiny test specs and an in-memory transport, so installing a model
writes a few bytes under ``tmp_path`` and never reaches the network.
"""

from __future__ import annotations

import asyncio
import errno
import hashlib
import threading
import urllib.error
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest
from element_queries import is_enabled_if_present
from model_fakes import (
    FINE_TUNED_PAYLOAD,
    SIX_STEMS_PAYLOAD,
    STANDARD_PAYLOAD,
    MemoryResponse,
    ScriptedTransport,
    tiny_specs,
)
from settings_about_harness import (
    Harness,
    is_enabled,
    only_element,
    open_page,
    open_settings,
)
from waits import settle_ui, wait_until

from stemforge import errors, i18n
from stemforge.errors import StemForgeError
from stemforge.jobs import Job, JobKind
from stemforge.models import ModelSpec, ModelWeightFile
from stemforge.ui import formatting
from stemforge.ui.components import settings as settings_component

pytestmark = pytest.mark.ui


@pytest.fixture
def harness(tmp_path: Path) -> Iterator[Harness]:
    item = Harness(root=tmp_path, model_specs=tiny_specs())
    item.runner.start()
    try:
        yield item
    finally:
        item.runner.stop(timeout=10)


def _download_harness(
    tmp_path: Path,
    outcomes: list[object],
    *,
    model_specs: tuple[ModelSpec, ...] | None = None,
) -> Harness:
    return Harness(
        root=tmp_path,
        model_specs=model_specs or tiny_specs(),
        model_transport=ScriptedTransport(outcomes),
    )


def test_hiding_a_model_failure_clears_its_announcement_latch() -> None:
    from stemforge.ui.announcements import AnnouncementLatch

    class Failure:
        visible = True

        def set_visibility(self, visible: bool) -> None:
            self.visible = visible

    failure = Failure()
    row = SimpleNamespace(
        failure_key=("storage.disk_full", None, None, False),
        failure=failure,
        failure_latch=AnnouncementLatch(),
    )

    settings_component.SettingsDialog._hide_model_failure(None, row)  # type: ignore[arg-type]

    assert row.failure_key is None
    assert failure.visible is False


def _two_file_spec(name: str, payloads: tuple[tuple[str, bytes], ...]) -> ModelSpec:
    """One pinned model whose bag members each produce one declared Stem."""
    stems = ("vocals", "drums")
    return ModelSpec(
        name=name,
        repo_id=f"example/{name}",
        revision=f"{name}-revision",
        stems=stems,
        files=tuple(
            ModelWeightFile(
                filename=filename,
                size_bytes=len(payload),
                sha256=hashlib.sha256(payload).hexdigest(),
                download_url=f"https://example.invalid/{filename}",
                source_url=f"https://example.invalid/{filename}",
                stem=stem,
            )
            for (filename, payload), stem in zip(payloads, stems, strict=True)
        ),
        licence="test licence",
        licence_notice="test notice",
    )


MODEL_WAIT_MESSAGE = "the Settings model row never reached the expected state"


def _visible(user, marker: str) -> bool:
    try:
        return any(element.visible for element in user.find(marker=marker).elements)
    except AssertionError:
        return False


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


def _assert_row_action(user, name: str, expected: str) -> None:
    """The right-side action slot carries exactly one visible action."""
    row = only_element(user, f"settings-model-{name}")
    action = only_element(user, f"settings-model-action-{name}")
    buttons = [
        descendant
        for descendant in action.descendants()
        if type(descendant).__name__ == "Button" and descendant.visible
    ]
    assert len(buttons) == 1, f"{name} should carry exactly {expected}, found {len(buttons)}"
    assert buttons[0].text == expected
    assert any("q-select" in set(item.classes) for item in row.descendants()) is False
    assert any("q-switch" in set(item.classes) for item in row.descendants()) is False
    assert any("sf-model-choice" in set(item.classes) for item in row.descendants()) is False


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
            ("htdemucs", "Standard", "4 stems · 1 MB · Installed", "Remove weights"),
            ("htdemucs_ft", "Fine-tuned", "4 stems · 4 MB · Not installed", "Download"),
            ("htdemucs_6s", "Six stems", "6 stems · 2 MB · Not installed", "Download"),
        )
        for name, label, state, action in expected:
            assert _row_label(user, name) == label
            status = only_element(user, f"settings-model-{name}-status")
            assert status.text == state
            assert "sf-fineprint" in set(status.classes)
            _assert_row_action(user, name, action)

        positions = _row_positions(user, tuple(name for name, _, _, _ in expected))
        assert positions == list(range(positions[0], positions[0] + len(expected)))


async def test_opening_settings_never_re_hashes_model_weights(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness.catalog.store("htdemucs").install_bytes(STANDARD_PAYLOAD)

    def unexpected(*args: object, **kwargs: object) -> None:
        raise AssertionError("opening Settings re-hashed the model weights")

    monkeypatch.setattr("stemforge.models.store.sha256_file", unexpected)
    monkeypatch.setattr("stemforge.models.store.ModelStore.verify", unexpected)

    async for user, _workspace_page in open_page(harness):
        await open_settings(user)

        assert only_element(user, "settings-model-htdemucs-status").text.endswith("Installed")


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
        _assert_row_action(user, "htdemucs", "Elimină ponderile")
        _assert_row_action(user, "htdemucs_ft", "Descarcă")
        _assert_row_action(user, "htdemucs_6s", "Descarcă")

        user.find(marker="settings-model-download-htdemucs_ft").click()
        await user.should_see(marker="settings-model-consent-dialog")
        assert only_element(user, "settings-model-consent-title").text == i18n.t(
            "separation.model.title"
        )
        assert only_element(user, "settings-model-consent-accept").text == i18n.t(
            "separation.model.accept"
        )
        assert only_element(user, "settings-model-consent-cancel").text == i18n.t("common.cancel")


async def test_download_opens_the_full_notice_over_settings_and_cancel_starts_nothing(
    harness: Harness,
) -> None:
    async for user, _workspace_page in open_page(harness):
        await open_settings(user)

        user.find(marker="settings-model-download-htdemucs").click()

        await user.should_see(marker="settings-model-consent-dialog")
        assert only_element(user, "settings-model-consent-title").text == i18n.t(
            "separation.model.title"
        )
        summary = only_element(user, "settings-model-consent-summary").text
        assert "Standard" in summary
        assert "1 file" in summary
        assert "1 MB" in summary
        assert "htdemucs" in only_element(user, "settings-model-consent-identity").text
        assert "htdemucs.safetensors" in only_element(user, "settings-model-consent-files").text
        assert (
            i18n.t("separation.model.notice")
            == only_element(user, "settings-model-consent-notice").text
        )
        assert (
            i18n.t("separation.model.consent")
            == only_element(user, "settings-model-consent-consent").text
        )
        assert only_element(user, "settings-model-consent-accept").text == i18n.t(
            "separation.model.accept"
        )
        await user.should_not_see(marker="model-licence-details")

        user.find(marker="settings-model-consent-cancel").click()
        await user.should_not_see(marker="settings-model-consent-dialog")

        assert [job for job in harness.runner.jobs() if job.kind.value == "model_install"] == []
        assert harness.service.model_consent() is None


async def test_confirming_the_notice_starts_the_existing_install_job(tmp_path: Path) -> None:
    harness = _download_harness(tmp_path, [MemoryResponse(STANDARD_PAYLOAD)])
    harness.runner.start()
    try:
        async for user, _workspace_page in open_page(harness):
            await open_settings(user)

            user.find(marker="settings-model-download-htdemucs").click()
            await user.should_see(marker="settings-model-consent-dialog")
            user.find(marker="settings-model-consent-accept").click()

            await user.should_not_see(marker="settings-model-consent-dialog")
            jobs = [job for job in harness.runner.jobs() if job.kind.value == "model_install"]
            assert len(jobs) == 1
            assert jobs[0].title == "htdemucs"
            assert harness.service.model_consent_is_current("htdemucs") is True
            assert harness.service.model_consent_is_current("htdemucs_ft") is True
    finally:
        harness.runner.stop(timeout=10)


async def test_the_row_shows_progress_and_cancel_while_the_install_runs(tmp_path: Path) -> None:
    gate = threading.Event()
    response = MemoryResponse(STANDARD_PAYLOAD, gate=gate, gate_after=2)
    harness = _download_harness(tmp_path, [response])
    harness.runner.start()
    try:
        async for user, _workspace_page in open_page(harness):
            await open_settings(user)
            user.find(marker="settings-model-download-htdemucs").click()
            await user.should_see(marker="settings-model-consent-dialog")
            user.find(marker="settings-model-consent-accept").click()
            assert await asyncio.to_thread(response.blocked.wait, 5)

            marker = "settings-model-download-progress-htdemucs"
            await wait_until(
                lambda user=user, marker=marker: _visible(user, marker), message=MODEL_WAIT_MESSAGE
            )
            progress = only_element(user, marker).text
            assert progress.startswith("Downloading the model… · ")
            assert progress.endswith("%")
            assert _visible(user, "settings-model-download-cancel-htdemucs") is True
            assert _visible(user, "settings-model-download-htdemucs") is False
            assert is_enabled(user, "settings-model-download-htdemucs_ft") is False
            assert is_enabled(user, "settings-model-download-htdemucs_6s") is False
            assert only_element(user, "settings-model-htdemucs-status").text.endswith(
                "Not installed"
            )

            user.find(marker="settings-model-download-cancel-htdemucs").click()
            gate.set()
            assert await asyncio.to_thread(harness.runner.wait_idle, 10) is True
            await wait_until(
                lambda user=user: _visible(user, "settings-model-download-htdemucs"),
                message=MODEL_WAIT_MESSAGE,
            )

            assert _visible(user, "settings-model-download-progress-htdemucs") is False
            assert _visible(user, "settings-model-error-htdemucs") is False
            assert harness.catalog.store("htdemucs").is_installed() is False
    finally:
        gate.set()
        harness.runner.stop(timeout=10)


async def test_an_install_started_through_the_service_appears_in_the_matching_row(
    tmp_path: Path,
) -> None:
    gate = threading.Event()
    response = MemoryResponse(FINE_TUNED_PAYLOAD, gate=gate, gate_after=2)
    harness = _download_harness(tmp_path, [response])
    harness.runner.start()
    try:
        harness.service.install_model("htdemucs_ft", accept_licence=True)
        assert await asyncio.to_thread(response.blocked.wait, 5)

        async for user, _workspace_page in open_page(harness):
            await open_settings(user)

            marker = "settings-model-download-progress-htdemucs_ft"
            await wait_until(
                lambda user=user, marker=marker: _visible(user, marker), message=MODEL_WAIT_MESSAGE
            )
            assert _visible(user, "settings-model-download-htdemucs_ft") is False
            assert _visible(user, "settings-model-download-cancel-htdemucs_ft") is True
            assert _visible(user, "settings-model-download-htdemucs") is True

            user.find(marker="settings-model-download-cancel-htdemucs_ft").click()
            gate.set()
            assert await asyncio.to_thread(harness.runner.wait_idle, 10) is True
            await wait_until(
                lambda user=user: _visible(user, "settings-model-download-htdemucs_ft"),
                message=MODEL_WAIT_MESSAGE,
            )
    finally:
        gate.set()
        harness.runner.stop(timeout=10)


async def test_a_card_started_install_appears_in_the_matching_row(tmp_path: Path) -> None:
    gate = threading.Event()
    response = MemoryResponse(STANDARD_PAYLOAD, gate=gate, gate_after=2)
    harness = _download_harness(tmp_path, [response])
    harness.runner.start()
    harness.import_local_track()
    try:
        async for user, _workspace_page in open_page(harness):
            track = harness.service.snapshot().tracks[0]
            user.find(marker=f"track-row-{track.track_id}").click()
            await user.should_see(marker="separation-gate")

            user.find(marker="model-download").click()
            assert await asyncio.to_thread(response.blocked.wait, 5)

            await open_settings(user)
            marker = "settings-model-download-progress-htdemucs"
            await wait_until(
                lambda user=user, marker=marker: _visible(user, marker), message=MODEL_WAIT_MESSAGE
            )
            assert _visible(user, "settings-model-download-cancel-htdemucs") is True
    finally:
        gate.set()
        harness.runner.stop(timeout=10)


async def test_model_actions_are_disabled_while_another_job_runs(harness: Harness) -> None:
    harness.catalog.store("htdemucs").install_bytes(STANDARD_PAYLOAD)
    gate = threading.Event()
    started = threading.Event()

    def wait(ctx) -> None:
        del ctx
        started.set()
        gate.wait(10)

    harness.runner.submit(Job(kind=JobKind.SEPARATE, identity=("model-busy",), run=wait))
    try:
        assert await asyncio.to_thread(started.wait, 5) is True

        async for user, _workspace_page in open_page(harness):
            await open_settings(user)

            assert is_enabled(user, "settings-model-remove-htdemucs") is False
            assert is_enabled(user, "settings-model-download-htdemucs_ft") is False
            assert is_enabled(user, "settings-model-download-htdemucs_6s") is False

            gate.set()
            assert await asyncio.to_thread(harness.runner.wait_idle, 10) is True
            marker = "settings-model-remove-htdemucs"
            await wait_until(
                lambda user=user, marker=marker: is_enabled_if_present(user, marker) is True,
                message=MODEL_WAIT_MESSAGE,
            )
            await wait_until(
                lambda user=user: (
                    is_enabled_if_present(user, "settings-model-download-htdemucs_ft") is True
                ),
                message=MODEL_WAIT_MESSAGE,
            )
    finally:
        gate.set()
        harness.runner.stop(timeout=10)


async def test_a_repeated_synchronous_model_download_failure_is_announced_again(
    harness: Harness,
    monkeypatch: pytest.MonkeyPatch,
    spoken: list[tuple[str, bool]],
) -> None:
    def fail_install(*args: object, **kwargs: object) -> str:
        raise StemForgeError(
            errors.SEPARATION_MODEL_DOWNLOAD_FAILED,
            "injected download failure",
            detail="reason=offline",
        )

    monkeypatch.setattr(harness.service, "install_model", fail_install)
    async for user, _workspace_page in open_page(harness):
        await open_settings(user)
        user.find(marker="settings-model-download-htdemucs").click()
        await user.should_see(marker="settings-model-consent-dialog")
        user.find(marker="settings-model-consent-accept").click()
        await user.should_see(marker="settings-model-error-htdemucs")
        user.find(marker="settings-model-download-retry-htdemucs").click()
        await user.should_see(marker="settings-model-consent-dialog")
        user.find(marker="settings-model-consent-accept").click()
        await settle_ui()

        expected = formatting.copy_for(errors.SEPARATION_MODEL_DOWNLOAD_FAILED, "offline").sentence
        assert [item for item in spoken if item[1]] == [(expected, True), (expected, True)]


async def test_an_offline_failure_shows_retry_details_and_the_installed_state(
    tmp_path: Path, spoken: list[tuple[str, bool]]
) -> None:
    harness = _download_harness(
        tmp_path,
        [urllib.error.URLError(OSError("offline")), MemoryResponse(STANDARD_PAYLOAD)],
    )
    harness.runner.start()
    try:
        async for user, _workspace_page in open_page(harness):
            await open_settings(user)
            user.find(marker="settings-model-download-htdemucs").click()
            await user.should_see(marker="settings-model-consent-dialog")
            user.find(marker="settings-model-consent-accept").click()
            assert await asyncio.to_thread(harness.runner.wait_idle, 10) is True

            await wait_until(
                lambda user=user: _visible(user, "settings-model-error-htdemucs"),
                message=MODEL_WAIT_MESSAGE,
            )
            await user.should_see("The model download failed.")
            await user.should_see("No connection. Check your network and try again.")
            assert only_element(user, "settings-model-error-htdemucs").props["role"] == "alert"
            expected = formatting.copy_for(
                errors.SEPARATION_MODEL_DOWNLOAD_FAILED, "offline"
            ).sentence
            assert [item for item in spoken if item[1]] == [(expected, True)]
            assert (
                errors.SEPARATION_MODEL_DOWNLOAD_FAILED
                in only_element(user, "settings-model-error-details-htdemucs-code").text
            )
            assert _visible(user, "settings-model-download-retry-htdemucs") is True
            assert is_enabled(user, "settings-model-download-retry-htdemucs") is True
            _assert_row_action(user, "htdemucs", "Download")

            user.find(marker="settings-model-download-retry-htdemucs").click()
            await user.should_see(marker="settings-model-consent-dialog")
            assert (
                len([job for job in harness.runner.jobs() if job.kind.value == "model_install"])
                == 1
            )

            user.find(marker="settings-model-consent-accept").click()
            assert await asyncio.to_thread(harness.runner.wait_idle, 10) is True
            status = only_element(user, "settings-model-htdemucs-status")
            await wait_until(
                lambda user=user, status=status: status.text.endswith("Installed"),
                message=MODEL_WAIT_MESSAGE,
            )

            assert only_element(user, "settings-model-weights-total").text == (
                "Model weights: 1 MB installed · 7 MB for all models"
            )
            assert _visible(user, "settings-model-download-htdemucs") is False
            assert _visible(user, "settings-model-error-htdemucs") is False
            assert harness.catalog.store("htdemucs").is_installed() is True
    finally:
        harness.runner.stop(timeout=10)


async def test_removing_weights_confirms_the_model_and_size_then_frees_them(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness.catalog.store("htdemucs").install_bytes(STANDARD_PAYLOAD)
    harness.catalog.store("htdemucs_6s").install_bytes(SIX_STEMS_PAYLOAD)
    toasts: list[str] = []
    monkeypatch.setattr(
        settings_component,
        "toast",
        lambda message, *, type=None: toasts.append(message),
    )

    async for user, _workspace_page in open_page(harness):
        await open_settings(user)

        user.find(marker="settings-model-remove-htdemucs").click()
        await user.should_see(marker="settings-model-remove-dialog")
        assert only_element(user, "settings-model-remove-title").text == (
            "Remove Standard weights?"
        )
        assert only_element(user, "settings-model-remove-body").text == (
            "This deletes 1 MB of model weights. Existing Stems are kept, "
            "and you can download them again later."
        )

        user.find(marker="settings-model-remove-cancel").click()
        await user.should_not_see(marker="settings-model-remove-dialog")
        assert harness.catalog.store("htdemucs").is_installed() is True
        assert toasts == []

        user.find(marker="settings-model-remove-htdemucs").click()
        await user.should_see(marker="settings-model-remove-dialog")
        user.find(marker="settings-model-remove-confirm").click()
        await user.should_not_see(marker="settings-model-remove-dialog")

        assert harness.catalog.store("htdemucs").is_installed() is False
        assert harness.catalog.store("htdemucs_ft").is_installed() is False
        assert harness.catalog.store("htdemucs_6s").is_installed() is True
        assert only_element(user, "settings-model-htdemucs-status").text == (
            "4 stems · 1 MB · Not installed"
        )
        _assert_row_action(user, "htdemucs", "Download")
        _assert_row_action(user, "htdemucs_6s", "Remove weights")
        assert only_element(user, "settings-model-weights-total").text == (
            "Model weights: 2 MB installed · 7 MB for all models"
        )
        assert toasts == ["Removed 1 MB of model weights."]


async def test_a_permission_failure_keeps_the_installed_state_and_shows_details(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = harness.catalog.store("htdemucs")
    store.install_bytes(STANDARD_PAYLOAD)
    weight = store.path()
    real_unlink = Path.unlink

    def denied(self: Path, *args: object, **kwargs: object) -> None:
        if self == weight:
            raise PermissionError(errno.EACCES, "Permission denied", str(self))
        real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", denied)

    async for user, _workspace_page in open_page(harness):
        await open_settings(user)
        user.find(marker="settings-model-remove-htdemucs").click()
        await user.should_see(marker="settings-model-remove-dialog")
        user.find(marker="settings-model-remove-confirm").click()

        await user.should_not_see(marker="settings-model-remove-dialog")
        await user.should_see(marker="settings-model-error-htdemucs")
        await user.should_see("StemForge can't write to")
        assert (
            errors.STORAGE_PERMISSION_DENIED
            in only_element(user, "settings-model-error-details-htdemucs-code").text
        )
        assert only_element(user, "settings-model-htdemucs-status").text.endswith("Installed")
        _assert_row_action(user, "htdemucs", "Remove weights")
        assert _visible(user, "settings-model-download-retry-htdemucs") is False
        assert store.is_installed() is True


async def test_a_generic_store_failure_shows_the_internal_copy(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = harness.catalog.store("htdemucs")
    store.install_bytes(STANDARD_PAYLOAD)
    weight = store.path()
    real_unlink = Path.unlink

    def broken(self: Path, *args: object, **kwargs: object) -> None:
        if self == weight:
            raise OSError(errno.EIO, "Input/output error", str(self))
        real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", broken)

    async for user, _workspace_page in open_page(harness):
        await open_settings(user)
        user.find(marker="settings-model-remove-htdemucs").click()
        await user.should_see(marker="settings-model-remove-dialog")
        user.find(marker="settings-model-remove-confirm").click()

        await user.should_see(marker="settings-model-error-htdemucs")
        await user.should_see("Something went wrong.")
        await user.should_see("Open the log for details, then try again.")
        await user.should_not_see("Separation failed while processing this track.")
        assert (
            errors.INTERNAL_UNEXPECTED
            in only_element(user, "settings-model-error-details-htdemucs-code").text
        )
        assert only_element(user, "settings-model-htdemucs-status").text.endswith("Installed")
        _assert_row_action(user, "htdemucs", "Remove weights")
        assert _visible(user, "settings-model-download-retry-htdemucs") is False
        assert store.is_installed() is True


async def test_a_partial_removal_shows_the_generic_failure_and_download_recovers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vocals = b"vocals" * 166_667
    drums = b"drums" * 200_000
    spec = _two_file_spec(
        "htdemucs",
        (("vocals.safetensors", vocals), ("drums.safetensors", drums)),
    )
    harness = _download_harness(tmp_path, [MemoryResponse(vocals)], model_specs=(spec,))
    harness.runner.start()
    store = harness.catalog.store("htdemucs")
    store.install_bytes({"vocals.safetensors": vocals, "drums.safetensors": drums})

    def partial_delete() -> bool:
        store.path("vocals.safetensors").unlink()
        raise StemForgeError(errors.SEPARATION_ENGINE_ERROR, "could not delete the cached model")

    monkeypatch.setattr(store, "delete", partial_delete)
    try:
        async for user, _workspace_page in open_page(harness):
            await open_settings(user)
            user.find(marker="settings-model-remove-htdemucs").click()
            await user.should_see(marker="settings-model-remove-dialog")
            user.find(marker="settings-model-remove-confirm").click()

            await user.should_not_see(marker="settings-model-remove-dialog")
            await user.should_see(marker="settings-model-error-htdemucs")
            await user.should_see("Something went wrong.")
            await user.should_see("Open the log for details, then try again.")
            assert (
                errors.INTERNAL_UNEXPECTED
                in only_element(user, "settings-model-error-details-htdemucs-code").text
            )
            assert only_element(user, "settings-model-htdemucs-status").text.endswith(
                "Not installed"
            )
            _assert_row_action(user, "htdemucs", "Download")
            assert _visible(user, "settings-model-download-retry-htdemucs") is False
            assert only_element(user, "settings-model-weights-total").text == (
                "Model weights: 0 MB installed · 2 MB for all models"
            )

            user.find(marker="settings-model-download-htdemucs").click()
            await user.should_see(marker="settings-model-consent-dialog")
            user.find(marker="settings-model-consent-accept").click()
            assert await asyncio.to_thread(harness.runner.wait_idle, 10) is True

            status = only_element(user, "settings-model-htdemucs-status")
            await wait_until(
                lambda status=status: status.text.endswith("Installed"), message=MODEL_WAIT_MESSAGE
            )
            assert _visible(user, "settings-model-error-htdemucs") is False
            _assert_row_action(user, "htdemucs", "Remove weights")
            assert only_element(user, "settings-model-weights-total").text == (
                "Model weights: 2 MB installed · 2 MB for all models"
            )
            assert store.verify().verified is True
    finally:
        harness.runner.stop(timeout=10)


async def test_a_removal_failure_stays_visible_while_another_model_downloads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = threading.Event()
    response = MemoryResponse(FINE_TUNED_PAYLOAD, gate=gate, gate_after=2)
    harness = _download_harness(tmp_path, [response])
    harness.runner.start()
    store = harness.catalog.store("htdemucs")
    store.install_bytes(STANDARD_PAYLOAD)

    def denied() -> bool:
        raise StemForgeError(errors.STORAGE_PERMISSION_DENIED, "could not delete the cached model")

    monkeypatch.setattr(store, "delete", denied)
    try:
        async for user, _workspace_page in open_page(harness):
            await open_settings(user)
            user.find(marker="settings-model-remove-htdemucs").click()
            await user.should_see(marker="settings-model-remove-dialog")
            user.find(marker="settings-model-remove-confirm").click()
            await user.should_see(marker="settings-model-error-htdemucs")

            harness.service.install_model("htdemucs_ft", accept_licence=True)
            assert await asyncio.to_thread(response.blocked.wait, 5) is True
            await wait_until(
                lambda user=user: _visible(user, "settings-model-download-progress-htdemucs_ft"),
                message=MODEL_WAIT_MESSAGE,
            )

            assert _visible(user, "settings-model-error-htdemucs") is True
            assert (
                errors.STORAGE_PERMISSION_DENIED
                in only_element(user, "settings-model-error-details-htdemucs-code").text
            )
            _assert_row_action(user, "htdemucs", "Remove weights")

            user.find(marker="settings-model-download-cancel-htdemucs_ft").click()
            gate.set()
            assert await asyncio.to_thread(harness.runner.wait_idle, 10) is True
            await wait_until(
                lambda user=user: _visible(user, "settings-model-error-htdemucs"),
                message=MODEL_WAIT_MESSAGE,
            )
    finally:
        gate.set()
        harness.runner.stop(timeout=10)


async def test_a_disk_full_failure_offers_clear_cached_audio(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_open = Path.open

    def no_space(self: Path, *args: object, **kwargs: object):
        if self.name.endswith(".partial"):
            raise OSError(errno.ENOSPC, "No space left on device")
        return real_open(self, *args, **kwargs)  # type: ignore[arg-type]

    toasts: list[str] = []
    monkeypatch.setattr(
        settings_component,
        "toast",
        lambda message, *, type=None: toasts.append(message),
    )
    monkeypatch.setattr(Path, "open", no_space)

    harness = _download_harness(tmp_path, [MemoryResponse(STANDARD_PAYLOAD)])
    harness.runner.start()
    try:
        async for user, _workspace_page in open_page(harness):
            await open_settings(user)
            user.find(marker="settings-model-download-htdemucs").click()
            await user.should_see(marker="settings-model-consent-dialog")
            user.find(marker="settings-model-consent-accept").click()
            assert await asyncio.to_thread(harness.runner.wait_idle, 10) is True

            await wait_until(
                lambda user=user: _visible(user, "settings-model-error-htdemucs"),
                message=MODEL_WAIT_MESSAGE,
            )
            assert (
                errors.STORAGE_DISK_FULL
                in only_element(user, "settings-model-error-details-htdemucs-code").text
            )
            assert _visible(user, "settings-model-clear-cache-htdemucs") is True
            assert is_enabled(user, "settings-model-clear-cache-htdemucs") is True
            _assert_row_action(user, "htdemucs", "Download")

            user.find(marker="settings-model-clear-cache-htdemucs").click()
            assert any("Cleared" in message for message in toasts)
    finally:
        harness.runner.stop(timeout=10)
