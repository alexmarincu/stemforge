"""Headless pins for focus preservation, reload view state, and native returns.

The browser script itself is covered by the unit contract; these tests exercise
the server-side keys, explicit restore calls, and the session view-state relay.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest
import settings_about_harness as dialog_switches
from media_fake import FakeMedia
from nicegui import ui as nicegui_ui
from test_export_flow import (
    DURATION_S,
    FakeFolderDialog,
    FakeOpenDialog,
    FakeSaveBackend,
    FlakyCommit,
)
from test_export_flow import (
    Harness as ExportHarness,
)
from test_export_flow import _import as import_export_track
from test_export_flow import _open_page as open_export_page
from test_export_flow import _open_sheet as open_export_sheet
from test_mixer_flow import TRACK_ID as MIXER_TRACK_ID
from test_mixer_flow import Harness as MixerHarness
from test_mixer_flow import _open_page as open_mixer_page
from test_mixer_flow import _select_track as select_mixer_track
from waits import NOT_SEE_RETRIES, SEE_RETRIES, finish_jobs, poll_page, settle_ui, wait_until

from warblekit import errors, i18n
from warblekit.errors import WarblekitError
from warblekit.pipeline import export_job
from warblekit.ui import page, semantics
from warblekit.ui.components.export import SaveOriginalFailure, SaveOriginalSpec
from warblekit.ui.failure import JobFailure

pytestmark = pytest.mark.ui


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


FOCUS_WAIT_MESSAGE = "the expected focus restore never ran"


def _assert_focus_key(user, marker: str, key: str) -> None:
    assert _only(user, marker).props.get("data-focus-key") == key


def _export_destination(export_harness: ExportHarness) -> Path:
    destination = export_harness.root / "exports"
    destination.mkdir()
    return destination


def _fail_native_dialog(
    monkeypatch: pytest.MonkeyPatch,
    target: object,
    method: str,
    message: str,
) -> None:
    async def fail(**_kwargs: object) -> None:
        raise WarblekitError(errors.INTERNAL_UNEXPECTED, message)

    monkeypatch.setattr(target, method, fail)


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
            "detail-remove": f"detail-remove-{track_id}",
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
        await poll_page(user, workspace_page)
        await user.should_see(marker="forget-recent", retries=SEE_RETRIES)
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
        await wait_until(
            lambda: semantics.restore_focus_script("import-audio") in recorded,
            message=FOCUS_WAIT_MESSAGE,
        )
        recorded.clear()
        user.find(marker="dropzone").click()
        await wait_until(
            lambda: semantics.restore_focus_script("dropzone") in recorded,
            message=FOCUS_WAIT_MESSAGE,
        )


async def test_accepted_open_dialog_leaves_focus_to_the_import_result(
    export_harness: ExportHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded = _record_javascript(monkeypatch)
    async for user, workspace_page in open_export_page(export_harness):
        source = export_harness.source_file("Accepted.wav")
        export_harness.open_dialog._selections = [(str(source),)]
        recorded.clear()
        user.find(marker="add-audio").click()
        await finish_jobs(export_harness, user, workspace_page, expected_jobs=1)
        assert semantics.restore_focus_script("import-audio") not in recorded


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
        await wait_until(
            lambda: semantics.restore_focus_script("youtube-action") in recorded,
            message=FOCUS_WAIT_MESSAGE,
        )


async def test_youtube_consent_returns_focus_to_the_control_that_opened_it(
    dialog_harness: dialog_switches.Harness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded = _record_javascript(monkeypatch)
    async for user, _workspace_page in dialog_switches.open_page(dialog_harness):
        await user.should_see(marker="youtube-row")
        user.find(marker="youtube-url").type("https://youtu.be/dQw4w9WgXcQ?t=5")
        recorded.clear()
        user.find(marker="youtube-url").trigger("keydown.enter")
        await user.should_see(marker="youtube-consent")
        dialog = next(item for item in user.find(kind=nicegui_ui.dialog).elements if item.value)
        with user:
            dialog.value = False
        await wait_until(
            lambda: semantics.restore_focus_script("youtube-url") in recorded,
            message=FOCUS_WAIT_MESSAGE,
        )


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
        await wait_until(
            lambda: semantics.restore_focus_script(None) in recorded, message=FOCUS_WAIT_MESSAGE
        )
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
        await wait_until(
            lambda: semantics.restore_focus_script("export-confirm") in recorded,
            message=FOCUS_WAIT_MESSAGE,
        )
        await user.should_see(marker="export-sheet")

        export_harness.save_backend.results = [str(destination / ".wav")]
        recorded.clear()
        user.find(marker="export-confirm").click()
        await wait_until(
            lambda: semantics.restore_focus_script("export-confirm") in recorded,
            message=FOCUS_WAIT_MESSAGE,
        )
        await user.should_see(i18n.t("common.file_name_required"))

        export_harness.save_backend.results = [None]
        recorded.clear()
        user.find(marker="save-original").click()
        await wait_until(
            lambda: semantics.restore_focus_script("export-save-original") in recorded,
            message=FOCUS_WAIT_MESSAGE,
        )
        await user.should_see(marker="export-sheet")

        export_harness.save_backend.results = [str(destination / "Chosen.wav")]
        recorded.clear()
        user.find(marker="export-confirm").click()
        await user.should_not_see(marker="export-sheet", retries=NOT_SEE_RETRIES)
        await wait_until(
            lambda: semantics.restore_focus_script("export-action") in recorded,
            message=FOCUS_WAIT_MESSAGE,
        )
        await finish_jobs(export_harness, user, workspace_page, expected_jobs=2)


async def test_export_batch_folder_dialog_cancel_restores_focus_and_key(
    export_harness: ExportHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded = _record_javascript(monkeypatch)
    async for user, workspace_page in open_export_page(export_harness):
        track_id = await import_export_track(export_harness, user, workspace_page)
        source_id = export_harness.service.snapshot().tracks[0].source_id
        export_harness.add_separation(source_id)
        await poll_page(user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker="output-export-vocals")

        user.find(marker="outputs-export-all").click()
        await user.should_see(marker="export-sheet")
        _assert_focus_key(user, "export-batch-folder-picker", "export-batch-folder-picker")

        export_harness.folder_dialog.results = [None]
        recorded.clear()
        user.find(marker="export-batch-folder-picker").click()
        await wait_until(
            lambda: semantics.restore_focus_script("export-batch-folder-picker") in recorded,
            message=FOCUS_WAIT_MESSAGE,
        )
        await user.should_see(marker="export-sheet")

        destination = _export_destination(export_harness)
        export_harness.folder_dialog.results = [destination]
        recorded.clear()
        user.find(marker="export-batch-folder-picker").click()
        await user.should_see(str(destination))
        assert semantics.restore_focus_script("export-batch-folder-picker") not in recorded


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
        await wait_until(
            lambda: semantics.restore_focus_script("save-original-choose-location") in recorded,
            message=FOCUS_WAIT_MESSAGE,
        )


async def test_language_reload_restores_selection_and_versions(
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
        await settle_ui()
        assert _only(user, f"output-tab-{render_key}").props.get("aria-pressed") == "true"

        user.find(marker="detail-settings").click()
        await user.should_see(marker="settings-dialog")
        recorded.clear()
        _only(user, "language-select").set_value("ro")
        await wait_until(lambda: reloads == [True], message="the language reload did not run")

        assert reloads == [True]
        expected = semantics.ReloadViewState(
            selected=MIXER_TRACK_ID,
            versions={MIXER_TRACK_ID: render_key},
            focus="detail-settings",
        )
        assert workspace_page._reload_view_state() == expected
        assert semantics.save_view_state_script(expected) in recorded
        payload = expected.payload()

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
        await wait_until(lambda: reloads == [True], message="the language reload did not run")

        expected = semantics.ReloadViewState(focus="open-settings")
        assert reloads == [True]
        assert workspace_page._reload_view_state() == expected
        assert semantics.save_view_state_script(expected) in recorded


async def test_native_save_failure_restores_focus_for_export_and_save_original(
    export_harness: ExportHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded = _record_javascript(monkeypatch)
    _fail_native_dialog(monkeypatch, export_harness.save_backend, "save_file", "native save failed")
    async for user, workspace_page in open_export_page(export_harness):
        await import_export_track(export_harness, user, workspace_page, name="Song.flac")
        await open_export_sheet(user)

        recorded.clear()
        user.find(marker="export-confirm").click()
        await wait_until(
            lambda: semantics.restore_focus_script("export-confirm") in recorded,
            message=FOCUS_WAIT_MESSAGE,
        )
        await user.should_see(marker="export-sheet")

        recorded.clear()
        user.find(marker="save-original").click()
        await wait_until(
            lambda: semantics.restore_focus_script("export-save-original") in recorded,
            message=FOCUS_WAIT_MESSAGE,
        )
        await user.should_see(marker="export-sheet")


async def test_accepted_mixdown_save_returns_focus_to_the_mixer_opener(
    export_harness: ExportHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded = _record_javascript(monkeypatch)
    async for user, workspace_page in open_export_page(export_harness):
        await import_export_track(export_harness, user, workspace_page)
        source_id = export_harness.service.snapshot().tracks[0].source_id
        export_harness.add_separation(source_id)
        await poll_page(user, workspace_page)
        await user.should_see(marker="mixer-export", retries=SEE_RETRIES)
        user.find(marker="mixer-export").click()
        await user.should_see(marker="export-sheet")
        destination = _export_destination(export_harness)
        export_harness.save_backend.results = [str(destination / "Mixdown.wav")]

        recorded.clear()
        user.find(marker="export-confirm").click()
        await user.should_not_see(marker="export-sheet", retries=NOT_SEE_RETRIES)
        await wait_until(
            lambda: semantics.restore_focus_script("mixer-export") in recorded,
            message=FOCUS_WAIT_MESSAGE,
        )
        await finish_jobs(export_harness, user, workspace_page, expected_jobs=2)
        assert (destination / "Mixdown.wav").is_file()


async def test_accepted_save_original_returns_focus_to_the_sheet_opener(
    export_harness: ExportHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded = _record_javascript(monkeypatch)
    async for user, workspace_page in open_export_page(export_harness):
        await import_export_track(export_harness, user, workspace_page, name="Song.flac")
        await open_export_sheet(user)
        destination = _export_destination(export_harness)
        export_harness.save_backend.results = [str(destination / "Saved.flac")]

        recorded.clear()
        user.find(marker="save-original").click()
        await user.should_not_see(marker="export-sheet", retries=NOT_SEE_RETRIES)
        await wait_until(
            lambda: semantics.restore_focus_script("export-action") in recorded,
            message=FOCUS_WAIT_MESSAGE,
        )
        await finish_jobs(export_harness, user, workspace_page, expected_jobs=2)


async def test_export_batch_choose_folder_cancel_and_error_restore_focus(
    export_harness: ExportHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded = _record_javascript(monkeypatch)
    async for user, workspace_page in open_export_page(export_harness):
        track_id = await import_export_track(export_harness, user, workspace_page)
        source_id = export_harness.service.snapshot().tracks[0].source_id
        export_harness.add_separation(source_id)
        destination = _export_destination(export_harness)
        export_harness.settings.set_export_dir(destination)
        await poll_page(user, workspace_page)
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker="output-export-vocals")

        real_commit = export_job._commit_without_overwrite
        monkeypatch.setattr(
            export_job,
            "_commit_without_overwrite",
            FlakyCommit(real_commit),
        )
        user.find(marker="outputs-export-all").click()
        await user.should_see(marker="export-sheet")
        user.find(marker="export-confirm").click()
        await user.should_not_see(marker="export-sheet", retries=NOT_SEE_RETRIES)
        await finish_jobs(export_harness, user, workspace_page, expected_jobs=2)
        await user.should_see(marker="export-batch-choose-folder", retries=SEE_RETRIES)

        export_harness.folder_dialog.results = [None]
        recorded.clear()
        user.find(marker="export-batch-choose-folder").click()
        await wait_until(
            lambda: semantics.restore_focus_script("export-batch-choose-folder") in recorded,
            message=FOCUS_WAIT_MESSAGE,
        )

        _fail_native_dialog(
            monkeypatch, export_harness.folder_dialog, "choose_folder", "folder dialog failed"
        )
        recorded.clear()
        user.find(marker="export-batch-choose-folder").click()
        await wait_until(
            lambda: semantics.restore_focus_script("export-batch-choose-folder") in recorded,
            message=FOCUS_WAIT_MESSAGE,
        )
        await user.should_see(marker="export-batch-bar")


async def test_save_original_choose_location_errors_restore_focus(
    export_harness: ExportHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded = _record_javascript(monkeypatch)
    real_save = export_harness.save_backend.save_file
    _fail_native_dialog(monkeypatch, export_harness.save_backend, "save_file", "native save failed")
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

        recorded.clear()
        user.find(marker="save-original-choose-location").click()
        await wait_until(
            lambda: semantics.restore_focus_script("save-original-choose-location") in recorded,
            message=FOCUS_WAIT_MESSAGE,
        )
        await user.should_see(marker="save-original-choose-location")

        monkeypatch.setattr(export_harness.save_backend, "save_file", real_save)
        export_harness.save_backend.results = [str(export_harness.root / "Song.wav")]

        def fail_submit(*_args: object, **_kwargs: object) -> str:
            raise WarblekitError(errors.INTERNAL_UNEXPECTED, "submit failed")

        monkeypatch.setattr(export_harness.service, "submit_save_original", fail_submit)
        recorded.clear()
        user.find(marker="save-original-choose-location").click()
        await wait_until(
            lambda: semantics.restore_focus_script("save-original-choose-location") in recorded,
            message=FOCUS_WAIT_MESSAGE,
        )
        await user.should_see(marker="save-original-failure")
