"""Headless pins for focus preservation, reload view state, and native returns.

The browser script itself is covered by the unit contract; these tests exercise
the server-side keys, explicit restore calls, and the session view-state relay.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Iterator

import pytest
import settings_about_harness as dialog_switches
from media_fake import FakeMedia
from nicegui import ui as nicegui_ui
from test_export_flow import (
    DURATION_S,
    FakeFolderDialog,
    FakeOpenDialog,
    FakeSaveBackend,
)
from test_export_flow import (
    Harness as ExportHarness,
)
from test_export_flow import _finish_jobs as finish_export_jobs
from test_export_flow import _import as import_export_track
from test_export_flow import _open_page as open_export_page
from test_export_flow import _open_sheet as open_export_sheet
from test_mixer_flow import TRACK_ID as MIXER_TRACK_ID
from test_mixer_flow import Harness as MixerHarness
from test_mixer_flow import _open_page as open_mixer_page
from test_mixer_flow import _select_track as select_mixer_track

from stemforge import errors, i18n
from stemforge.ui import page, semantics
from stemforge.ui.components.export import SaveOriginalFailure, SaveOriginalSpec
from stemforge.ui.failure import JobFailure

pytestmark = pytest.mark.ui


@pytest.fixture
def mixer_harness(tmp_path) -> MixerHarness:
    return MixerHarness(root=tmp_path, media=FakeMedia())


@pytest.fixture
def dialog_harness(tmp_path) -> Iterator[dialog_switches.Harness]:
    item = dialog_switches.Harness(root=tmp_path)
    item.runner.start()
    try:
        yield item
    finally:
        item.runner.stop(timeout=10)


@pytest.fixture
def export_harness(tmp_path) -> Iterator[ExportHarness]:
    item = ExportHarness(
        root=tmp_path,
        media=FakeMedia(duration_s=DURATION_S),
        open_dialog=FakeOpenDialog(),
        save_backend=FakeSaveBackend(),
        folder_dialog=FakeFolderDialog(),
    )
    item.runner.start()
    try:
        yield item
    finally:
        item.runner.stop(timeout=10)


def _only(user, marker: str):
    return dialog_switches.only_element(user, marker)


def _count(user, marker: str) -> int:
    try:
        return len(list(user.find(marker=marker).elements))
    except AssertionError:
        return 0


def _record_javascript(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []

    def record(code: str, *, timeout: float = 1.0) -> None:
        calls.append(code)

    monkeypatch.setattr(nicegui_ui, "run_javascript", record)
    return calls


async def _wait_until(predicate: Callable[[], bool], *, timeout: float = 2.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("timed out waiting for the expected focus call")


def _assert_focus_key(user, marker: str, key: str) -> None:
    assert _only(user, marker).props.get("data-focus-key") == key


async def test_page_controls_carry_explicit_focus_keys(mixer_harness: MixerHarness) -> None:
    mixer_harness.add_separation()
    render_key = mixer_harness.add_master_render()
    async for user, _workspace_page in open_mixer_page(mixer_harness):
        await select_mixer_track(user)
        track_id = MIXER_TRACK_ID

        expected = {
            "add-audio": "import-audio",
            "youtube-action": "youtube-action",
            f"track-row-{track_id}": f"track-row-{track_id}",
            f"track-play-{track_id}": f"track-play-{track_id}",
            "remove-track": f"track-remove-{track_id}",
            "open-shortcuts": "open-shortcuts",
            "open-settings": "open-settings",
            "open-about": "open-about",
            "detail-settings": "detail-settings",
            "detail-remove": "detail-remove",
            "transport-play": "transport-play",
            "seek": "seek",
            "waveform-handle-in": "section-handle-in",
            "waveform-handle-out": "section-handle-out",
            "section-in": "section-in",
            "section-out": "section-out",
            "section-clear": "section-clear",
            "section-export": "section-export",
            "ab-original": "ab-original",
            "ab-preview": "ab-render",
            "mixer-toggle": "mixer-toggle",
            "export-action": "export-action",
            "mixer-export": "mixer-export",
            "mixer-reset": "mixer-reset",
            "mixer-mute-vocals": "mixer-mute-vocals",
            "mixer-solo-vocals": "mixer-solo-vocals",
            "mixer-gain-vocals": "mixer-gain-vocals",
            "pitch-down": "pitch-down",
            "pitch-up": "pitch-up",
            "pitch-speed": "pitch-speed",
            "pitch-speed-preset-100": "pitch-speed-preset-100",
            "pitch-primary": "pitch-primary",
            "separation-model-htdemucs": "separation-model-htdemucs",
            "model-download": "model-download",
            "model-licence-details": "model-licence-details",
            "outputs-export-all": "outputs-export-all",
            "output-tab-original": "output-tab-original",
            f"output-tab-{render_key}": f"output-tab-{render_key}",
            "output-play-original": "output-play-original",
            "output-export-original": "output-export-original",
            "outputs-show-more": "outputs-stem-toggle",
        }
        for marker, key in expected.items():
            _assert_focus_key(user, marker, key)


async def test_recent_rows_and_forget_actions_carry_explicit_focus_keys(
    dialog_harness: dialog_switches.Harness,
) -> None:
    dialog_harness.import_local_track("Gone.wav")
    (dialog_harness.root / "Gone.wav").unlink()
    async for user, workspace_page in dialog_switches.open_page(dialog_harness):
        with user:
            workspace_page.poll()
        await user.should_see(marker="forget-recent")
        source_id = dialog_harness.service.recent_files()[0].source_id
        _assert_focus_key(user, "recent-row", f"recent-row-{source_id}")
        _assert_focus_key(user, "forget-recent", f"recent-forget-{source_id}")


async def test_open_dialog_cancel_restores_focus_to_each_opener(
    dialog_harness: dialog_switches.Harness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded = _record_javascript(monkeypatch)
    async for user, _workspace_page in dialog_switches.open_page(dialog_harness):
        user.find(marker="add-audio").click()
        await _wait_until(lambda: semantics.restore_focus_script("import-audio") in recorded)
        recorded.clear()
        user.find(marker="dropzone").click()
        await _wait_until(lambda: semantics.restore_focus_script("dropzone") in recorded)


async def test_closing_the_youtube_modal_returns_focus_to_its_opener(
    dialog_harness: dialog_switches.Harness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded = _record_javascript(monkeypatch)
    async for user, _workspace_page in dialog_switches.open_page(dialog_harness):
        user.find(marker="youtube-action").click()
        await user.should_see(marker="youtube-modal")
        with user.scope(marker="youtube-modal"):
            _assert_focus_key(user, "youtube-url", "youtube-modal-url")
            _assert_focus_key(user, "youtube-import", "youtube-modal-import")
        recorded.clear()
        user.find(marker="youtube-modal-close").click()
        await user.should_not_see(marker="youtube-modal")
        await _wait_until(lambda: semantics.restore_focus_script("youtube-action") in recorded)


async def test_confirming_remove_restores_focus_through_the_fallback(
    dialog_harness: dialog_switches.Harness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded = _record_javascript(monkeypatch)
    for name in ("One.wav", "Two.wav"):
        source = dialog_harness.root / name
        source.write_bytes(f"fake audio for {name}".encode())
        dialog_harness.service.import_local(source)
        assert dialog_harness.runner.wait_idle(10) is True
    async for user, _workspace_page in dialog_switches.open_page(dialog_harness):
        first, second = dialog_harness.service.snapshot().tracks
        user.find(marker=f"track-row-{first.track_id}").click()
        await user.should_see(marker="track-detail")
        user.find(marker="detail-remove").click()
        await user.should_see(marker="remove-dialog")
        recorded.clear()
        user.find(marker="confirm-remove").click()
        await _wait_until(lambda: semantics.restore_focus_script(None) in recorded)
        await user.should_not_see(marker="remove-dialog")
        assert _only(user, f"track-row-{second.track_id}").props.get("aria-current") == "true"


async def test_export_sheet_keys_and_native_save_dialog_focus_returns(
    export_harness: ExportHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded = _record_javascript(monkeypatch)
    async for user, workspace_page in open_export_page(export_harness):
        await import_export_track(export_harness, user, workspace_page)
        await open_export_sheet(user)

        for marker, key in (
            ("export-format-wav24", "export-format-wav24"),
            ("export-format-flac24", "export-format-flac24"),
            ("export-format-mp3_320", "export-format-mp3_320"),
            ("export-normalize", "export-normalize"),
            ("save-original", "export-save-original"),
            ("export-cancel", "export-cancel"),
            ("export-confirm", "export-confirm"),
        ):
            _assert_focus_key(user, marker, key)

        destination = export_harness.root / "exports"
        destination.mkdir()

        export_harness.save_backend.results = [None]
        recorded.clear()
        user.find(marker="export-confirm").click()
        await _wait_until(lambda: semantics.restore_focus_script("export-confirm") in recorded)
        await user.should_see(marker="export-sheet")

        export_harness.save_backend.results = [str(destination / ".wav")]
        recorded.clear()
        user.find(marker="export-confirm").click()
        await _wait_until(lambda: semantics.restore_focus_script("export-confirm") in recorded)
        await user.should_see(i18n.t("common.file_name_required"))

        export_harness.save_backend.results = [None]
        recorded.clear()
        user.find(marker="save-original").click()
        await _wait_until(
            lambda: semantics.restore_focus_script("export-save-original") in recorded
        )
        await user.should_see(marker="export-sheet")

        export_harness.save_backend.results = [str(destination / "Chosen.wav")]
        recorded.clear()
        user.find(marker="export-confirm").click()
        await user.should_not_see(marker="export-sheet", retries=20)
        await _wait_until(lambda: semantics.restore_focus_script("export-action") in recorded)
        await finish_export_jobs(export_harness, user, workspace_page, expected_jobs=2)


async def test_export_batch_folder_dialog_cancel_restores_focus_and_key(
    export_harness: ExportHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded = _record_javascript(monkeypatch)
    async for user, workspace_page in open_export_page(export_harness):
        track_id = await import_export_track(export_harness, user, workspace_page)
        source_id = export_harness.service.snapshot().tracks[0].source_id
        export_harness.add_separation(source_id)
        with user:
            workspace_page.poll()
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker="output-export-vocals")

        user.find(marker="outputs-export-all").click()
        await user.should_see(marker="export-sheet")
        _assert_focus_key(user, "export-batch-folder-picker", "export-batch-folder-picker")

        export_harness.folder_dialog.results = [None]
        recorded.clear()
        user.find(marker="export-batch-folder-picker").click()
        await _wait_until(
            lambda: semantics.restore_focus_script("export-batch-folder-picker") in recorded
        )
        await user.should_see(marker="export-sheet")


async def test_save_original_choose_location_cancel_restores_focus(
    export_harness: ExportHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded = _record_javascript(monkeypatch)
    async for user, workspace_page in open_export_page(export_harness):
        track_id = await import_export_track(export_harness, user, workspace_page)
        spec = SaveOriginalSpec(
            track_id=track_id,
            suffix=".wav",
            destination_dir=export_harness.root,
            destination_name="Song.wav",
        )
        workspace_page._export_notice = SaveOriginalFailure(
            spec,
            failure=JobFailure(errors.EXPORT_WRITE_FAILED, retryable=True),
        )
        with user:
            workspace_page._job_bar.refresh()
        await user.should_see(marker="save-original-choose-location")

        export_harness.save_backend.results = [None]
        recorded.clear()
        user.find(marker="save-original-choose-location").click()
        await _wait_until(
            lambda: semantics.restore_focus_script("save-original-choose-location") in recorded
        )


async def test_language_reload_restores_selection_versions_and_detail_focus(
    mixer_harness: MixerHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    render_key = mixer_harness.add_master_render()
    recorded = _record_javascript(monkeypatch)
    reloads: list[bool] = []
    monkeypatch.setattr(page.ui.navigate, "reload", lambda: reloads.append(True))
    payload: dict[str, object] = {}
    async for user, workspace_page in open_mixer_page(mixer_harness):
        await select_mixer_track(user)
        user.find(marker=f"output-tab-{render_key}").click()
        await asyncio.sleep(0)
        assert _only(user, f"output-tab-{render_key}").props.get("aria-pressed") == "true"

        user.find(marker="detail-settings").click()
        await user.should_see(marker="settings-dialog")
        recorded.clear()
        _only(user, "language-select").set_value("ro")
        await asyncio.sleep(0)

        assert reloads == [True]
        expected = {
            "selected": MIXER_TRACK_ID,
            "versions": {MIXER_TRACK_ID: render_key},
            "focus": "detail-settings",
        }
        assert workspace_page._reload_view_state() == expected
        assert semantics.save_view_state_script(expected) in recorded
        payload = expected

    recorded.clear()
    async for user, _workspace_page in open_mixer_page(mixer_harness):
        assert _count(user, "track-detail") == 0
        layout = user.client.layout
        listener = next(
            item for item in layout._event_listeners.values() if item.type == "sf_view_state"
        )
        user.client.handle_event(
            {
                "id": layout.id,
                "listener_id": listener.id,
                "args": [json.dumps(payload)],
            }
        )
        await user.should_see(marker="track-detail")
        assert _only(user, f"track-row-{MIXER_TRACK_ID}").props.get("aria-current") == "true"
        assert _only(user, f"output-tab-{render_key}").props.get("aria-pressed") == "true"
        assert semantics.restore_focus_script("detail-settings") in recorded


async def test_language_reload_from_the_footer_remembers_its_opener(
    dialog_harness: dialog_switches.Harness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded = _record_javascript(monkeypatch)
    reloads: list[bool] = []
    monkeypatch.setattr(page.ui.navigate, "reload", lambda: reloads.append(True))
    dialog_harness.context.on_language_change = None
    async for user, workspace_page in dialog_switches.open_page(dialog_harness):
        await dialog_switches.open_settings(user)
        recorded.clear()
        _only(user, "language-select").set_value("ro")
        await asyncio.sleep(0)

        expected = {"selected": None, "versions": {}, "focus": "open-settings"}
        assert reloads == [True]
        assert workspace_page._reload_view_state() == expected
        assert semantics.save_view_state_script(expected) in recorded
