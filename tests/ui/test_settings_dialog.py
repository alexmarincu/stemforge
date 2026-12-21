"""Headless tests for the Settings dialog: storage, model inventory, behaviour, and support.

The OS opener is injected; no test launches a file manager. The two cache clears
are disabled while any Job runs. Settings opens directly from the footer, not
through About.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest
from element_queries import is_enabled_if_present
from settings_about_harness import (
    FailingOpener,
    Harness,
    is_enabled,
    only_element,
    open_about,
    open_page,
    open_settings,
)
from waits import settle_ui, wait_until

from stemforge import errors, i18n
from stemforge.domain.export_template import DEFAULT_EXPORT_FILENAME_TEMPLATE
from stemforge.domain.section import Section
from stemforge.jobs import Job, JobKind, JobState
from stemforge.pipeline.export_names import MAX_BASE_CHARS
from stemforge.settings import RestoreEntry, SettingsStore
from stemforge.ui import formatting, page
from stemforge.ui.components import settings as settings_component

pytestmark = pytest.mark.ui


@pytest.fixture
def harness(tmp_path: Path) -> Iterator[Harness]:
    item = Harness(root=tmp_path)
    item.runner.start()
    try:
        yield item
    finally:
        item.runner.stop(timeout=10)


async def _wait_until_enabled(user, marker: str) -> None:
    """The modal re-enables storage controls on its own poll; wait for that state."""
    await wait_until(
        lambda: is_enabled_if_present(user, marker) is True,
        message=f"{marker} stayed disabled",
    )


def _storage_row_labels(user) -> list[str]:
    """The Storage section's setting-row labels, in the order they render."""
    labels: list[str] = []
    for row in only_element(user, "settings-dialog").default_slot.children:
        if "sf-setting-row" not in set(row.classes):
            continue
        main = next(
            (item for item in row.default_slot.children if "sf-setting-main" in set(item.classes)),
            None,
        )
        if main is None:
            continue
        label = next(
            (
                item
                for item in main.default_slot.children
                if "sf-setting-label" in set(item.classes)
            ),
            None,
        )
        if label is not None:
            labels.append(label.text)
    return labels


def _section_titles(user) -> list[str]:
    """The Settings card's section headings, in render order."""
    titles: list[str] = []
    for row in only_element(user, "settings-dialog").default_slot.children:
        if "sf-card-title" not in set(row.classes):
            continue
        titles.append(row.text)
    return titles


def _preview_rows(user) -> dict[str, str]:
    return {
        key: only_element(user, f"export-template-preview-{key}").text
        for key in ("original", "stem", "shifted_speed_stem", "mixdown", "section")
    }


async def test_the_restore_row_follows_clear_recent_and_shows_the_recorded_count(
    harness: Harness,
) -> None:
    # The Sources are absent; the row must show the record, never re-validate it.
    harness.settings.set_restore(
        (
            RestoreEntry(source_id="src-missing-a", position=0),
            RestoreEntry(source_id="src-missing-b", version_key="render-b", position=1),
        )
    )

    async for user, _workspace_page in open_page(harness):
        await open_settings(user)

        labels = _storage_row_labels(user)
        assert labels.index(i18n.t("settings.restore_label")) == (
            labels.index(i18n.t("settings.recent_clear")) + 1
        )
        assert labels.index(i18n.t("settings.restore_label")) < labels.index(
            i18n.t("settings.youtube_cache_label")
        )
        assert only_element(user, "settings-restore-size").text == i18n.t(
            "settings.restore_count", count=2
        )
        assert only_element(user, "clear-restore").text == i18n.t("settings.restore_clear")
        assert is_enabled(user, "clear-restore") is True


async def test_the_empty_restore_row_shows_nothing_to_restore_and_a_disabled_clear(
    harness: Harness,
) -> None:
    async for user, _workspace_page in open_page(harness):
        await open_settings(user)

        assert only_element(user, "settings-restore-size").text == i18n.t("settings.restore_empty")
        assert is_enabled(user, "clear-restore") is False


async def test_clearing_the_restore_row_keeps_recent_files_and_cached_audio(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness.import_local_track()
    source = next(iter(harness.service.snapshot().tracks)).source
    cached_source = harness.paths.cache / "sources" / source.source_id
    user_file = harness.root / "Local Song.wav"
    toasts: list[tuple[str, str | None]] = []
    monkeypatch.setattr(
        settings_component,
        "toast",
        lambda message, *, type=None: toasts.append((message, type)),
    )

    assert harness.service.restore_count() == 1
    assert [entry.source_id for entry in harness.settings.recent_files()] == [source.source_id]

    async for user, _workspace_page in open_page(harness):
        await open_settings(user)
        user.find(marker="clear-restore").click()

        assert harness.service.restore_count() == 0
        assert harness.settings.restore_entries() == ()
        assert [entry.source_id for entry in harness.settings.recent_files()] == [source.source_id]
        assert cached_source.is_dir()
        assert user_file.is_file()
        assert toasts == [(i18n.t("settings.restore_cleared"), "positive")]
        assert only_element(user, "settings-restore-size").text == i18n.t("settings.restore_empty")
        assert is_enabled(user, "clear-restore") is False


async def test_the_row_reads_the_record_each_time_the_dialog_opens(harness: Harness) -> None:
    async for user, _workspace_page in open_page(harness):
        await open_settings(user)
        assert only_element(user, "settings-restore-size").text == i18n.t("settings.restore_empty")
        user.find(marker="settings-close").click()

        harness.settings.set_restore((RestoreEntry(source_id="src-missing", position=0),))
        await open_settings(user)

        assert only_element(user, "settings-restore-size").text == i18n.t(
            "settings.restore_count", count=1
        )
        assert is_enabled(user, "clear-restore") is True


async def test_settings_shows_storage_behaviour_and_support(harness: Harness) -> None:
    async for user, _workspace_page in open_page(harness):
        await open_settings(user)

        await user.should_see("Settings")
        await user.should_see(i18n.t("settings.storage"))
        await user.should_see(i18n.t("settings.behaviour"))
        await user.should_see(i18n.t("settings.support"))
        for marker in (
            "settings-cache-size",
            "settings-recent-size",
            "settings-restore-size",
            "youtube-cache-size",
            "clear-cached-audio",
            "clear-recent",
            "clear-restore",
            "clear-youtube-cache",
            "open-log-folder",
            "settings-copy-diagnostics",
            "youtube-toggle",
            "language-select",
        ):
            await user.should_see(marker=marker)
        assert only_element(user, "settings-youtube-note").text == i18n.t("settings.youtube_note")
        assert only_element(user, "settings-close-note").text == i18n.t("settings.close_note")
        assert only_element(user, "settings-partial-note").text == i18n.t("settings.partial_note")
        await user.should_see(".partial")

        # The legal and version rows stay in About.
        for marker in (
            "about-version",
            "about-licence",
            "about-notices",
            "about-source-offer",
            "about-open-licences",
            "about-weights-note",
        ):
            await user.should_not_see(marker=marker)


async def test_the_settings_sections_render_in_order(
    harness: Harness,
) -> None:
    async for user, _workspace_page in open_page(harness):
        await open_settings(user)

        assert _section_titles(user) == [
            i18n.t("settings.storage"),
            i18n.t("settings.separation_models.section"),
            i18n.t("settings.behaviour"),
            i18n.t("settings.export.section"),
            i18n.t("settings.support"),
        ]
        preview_title = only_element(user, "export-template-preview-title")
        assert preview_title.text == i18n.t("settings.export.preview_title")
        assert "sf-versions-label" in set(preview_title.classes)
        assert only_element(user, "export-template-input").value == (
            DEFAULT_EXPORT_FILENAME_TEMPLATE
        )
        assert only_element(user, "export-template-tokens").text == (
            "{track}, {output}, {version}, {pitch}, {speed}, {section}"
        )
        assert only_element(user, "export-template-reset").text == i18n.t("settings.export.reset")
        assert only_element(user, "export-template-fineprint").text == i18n.t(
            "settings.export.preview_fineprint"
        )
        assert _preview_rows(user) == {
            "original": "Example Track",
            "stem": "Example Track - Vocals",
            "shifted_speed_stem": "Example Track - Vocals +3st 90pct",
            "mixdown": "Example Track - Mixdown",
            "section": "Example Track [0m45.250s-1m10.000s]",
        }


async def test_typing_a_valid_template_persists_it_and_updates_the_preview(
    harness: Harness,
) -> None:
    async for user, _workspace_page in open_page(harness):
        await open_settings(user)

        user.find(marker="export-template-input").clear().type("{track}[ ({output})]")
        await settle_ui()

        assert harness.settings.export_filename_template == "{track}[ ({output})]"
        assert SettingsStore(harness.paths).export_filename_template == "{track}[ ({output})]"
        assert only_element(user, "export-template-preview-original").text == "Example Track"
        assert only_element(user, "export-template-preview-stem").text == ("Example Track (Vocals)")
        await user.should_not_see(marker="export-template-error")

        user.find(marker="settings-close").click()
        await settle_ui()
        await open_settings(user)
        assert only_element(user, "export-template-input").value == "{track}[ ({output})]"
        assert only_element(user, "export-template-preview-shifted_speed_stem").text == (
            "Example Track (Vocals)"
        )


async def test_an_invalid_template_shows_the_error_and_keeps_the_last_valid_value(
    harness: Harness, spoken: list[tuple[str, bool]]
) -> None:
    async for user, _workspace_page in open_page(harness):
        await open_settings(user)
        user.find(marker="export-template-input").clear().type("{track}[ ({output})]")
        await settle_ui()

        user.find(marker="export-template-input").clear().type("{artist}")
        await settle_ui()

        assert harness.settings.export_filename_template == "{track}[ ({output})]"
        error = only_element(user, "export-template-error")
        assert error.visible is True
        assert error.props.get("role") == "alert"
        assert error.text == i18n.t("settings.export.error.unknown_token", token="artist")
        assert (error.text, True) in spoken
        assert only_element(user, "export-template-preview-stem").text == ("Example Track (Vocals)")

        user.find(marker="settings-close").click()
        await settle_ui()
        await open_settings(user)
        assert only_element(user, "export-template-input").value == "{track}[ ({output})]"
        await user.should_not_see(marker="export-template-error")


async def test_reset_restores_and_persists_the_shipped_default(harness: Harness) -> None:
    async for user, _workspace_page in open_page(harness):
        await open_settings(user)
        user.find(marker="export-template-input").clear().type("{output} - {track}")
        await settle_ui()
        assert harness.settings.export_filename_template == "{output} - {track}"

        user.find(marker="export-template-reset").click()
        await settle_ui()

        assert harness.settings.export_filename_template == DEFAULT_EXPORT_FILENAME_TEMPLATE
        assert only_element(user, "export-template-input").value == (
            DEFAULT_EXPORT_FILENAME_TEMPLATE
        )
        assert only_element(user, "export-template-preview-stem").text == ("Example Track - Vocals")
        user.find(marker="settings-close").click()
        await settle_ui()
        await open_settings(user)
        assert only_element(user, "export-template-input").value == (
            DEFAULT_EXPORT_FILENAME_TEMPLATE
        )


async def test_the_preview_uses_the_selected_track_title(harness: Harness) -> None:
    harness.import_local_track("Local Song.wav")
    async for user, _workspace_page in open_page(harness):
        track_id = harness.service.snapshot().tracks[0].track_id
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker="track-detail")

        await open_settings(user)
        assert only_element(user, "export-template-preview-original").text == "Local Song"
        assert only_element(user, "export-template-preview-stem").text == ("Local Song - Vocals")


async def test_the_preview_section_uses_the_selected_tracks_committed_boundaries(
    harness: Harness,
) -> None:
    harness.import_local_track("Local Song.wav")
    async for user, _workspace_page in open_page(harness):
        track_id = harness.service.snapshot().tracks[0].track_id
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker="track-detail")
        harness.service.set_section(track_id, "original", Section(0, 44_100))

        await open_settings(user)
        assert _preview_rows(user)["section"] == ("Local Song [0m00.000s-0m01.000s]")

        user.find(marker="export-template-input").clear().type("{track}[ {section}]")
        await settle_ui()
        assert only_element(user, "export-template-preview-section").text == (
            "Local Song [0m00.000s-0m01.000s]"
        )


async def test_the_preview_preserves_a_unicode_track_title(harness: Harness) -> None:
    harness.import_local_track("Björk.wav")
    async for user, _workspace_page in open_page(harness):
        track_id = harness.service.snapshot().tracks[0].track_id
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker="track-detail")

        await open_settings(user)
        assert _preview_rows(user)["original"] == "Björk"
        assert _preview_rows(user)["stem"] == "Björk - Vocals"


async def test_the_preview_shortens_a_long_track_title_to_the_base_cap(
    harness: Harness,
) -> None:
    harness.import_local_track(f"{'a' * 200}.wav")
    async for user, _workspace_page in open_page(harness):
        track_id = harness.service.snapshot().tracks[0].track_id
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker="track-detail")

        await open_settings(user)
        rows = _preview_rows(user)
        assert rows["original"] == "a" * MAX_BASE_CHARS
        assert len(rows["stem"]) == MAX_BASE_CHARS
        assert rows["stem"].endswith(" - Vocals")


async def test_the_export_copy_renders_in_romanian(harness: Harness) -> None:
    assert i18n.set_language("ro", system_locale="ro_RO.UTF-8") == "ro"
    async for user, _workspace_page in open_page(harness):
        await open_settings(user)

        await user.should_see("Șablon nume fișier export")
        assert only_element(user, "export-template-tokens").text == (
            "{track}, {output}, {version}, {pitch}, {speed}, {section}"
        )
        assert only_element(user, "export-template-reset").text == (
            "Resetează la valoarea implicită"
        )
        assert only_element(user, "export-template-preview-stem").text == ("Piesă exemplu - Vocals")
        assert only_element(user, "export-template-preview-label-shifted_speed_stem").text == (
            "Stem transpus și încetinit"
        )
        user.find(marker="export-template-input").clear().type("{artist}")
        await settle_ui()
        assert only_element(user, "export-template-error").text == ("Token necunoscut: {artist}.")


async def test_the_language_row_is_first_and_persists_without_reloading(
    harness: Harness,
) -> None:
    from nicegui import app

    async for user, _workspace_page in open_page(harness):
        await open_settings(user)

        await user.should_see("Language")
        await user.should_see("Changes apply immediately.")
        select = only_element(user, "language-select")
        assert select.value == "system"
        assert select.options == {
            "system": "System (English)",
            "en": "English",
            "ro": "Română",
        }

        select.set_value("en")

        assert harness.service.language_preference() == "en"
        assert harness.language_changes == ["en"]
        assert i18n.preference() == "en"
        assert app.config.language == "en-GB"


async def test_the_system_option_shows_the_system_language_not_the_override(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness.settings.set_language("en")
    monkeypatch.setattr(i18n, "system_locale", lambda: "ro_RO.UTF-8")

    async for user, _workspace_page in open_page(harness):
        await open_settings(user)

        select = only_element(user, "language-select")
        assert select.value == "en"
        assert select.options["system"] == "System (Română)"


async def test_a_language_change_persists_and_reloads_the_page(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    reloads: list[bool] = []
    monkeypatch.setattr(page.ui.navigate, "reload", lambda: reloads.append(True))
    harness.context.on_language_change = None

    async for user, _workspace_page in open_page(harness):
        await open_settings(user)

        only_element(user, "language-select").set_value("ro")

        assert harness.service.language_preference() == "ro"
        assert reloads == [True]


async def test_a_rebuilt_page_keeps_a_running_job_and_starts_without_a_preview(
    harness: Harness,
) -> None:
    """A reload rebuilds transient page state; the service and Job ledger survive.

    The player is page-owned, so Preview starts empty on the rebuilt page even
    while the shared runner keeps the running Job.
    """
    gate = threading.Event()
    started = threading.Event()

    def wait(ctx) -> None:
        started.set()
        gate.wait(10)

    harness.import_local_track("Reload Source.wav")
    track_id = harness.service.snapshot().tracks[0].track_id
    job_id = harness.runner.submit(
        Job(kind=JobKind.SEPARATE, identity=("reload-survival",), run=wait)
    )
    try:
        assert await asyncio.to_thread(started.wait, 5) is True
        assert harness.runner.snapshot(job_id).state is JobState.RUNNING

        async for user, _first in open_page(harness):
            user.find(marker=f"track-row-{track_id}").click()
            await user.should_see(marker="output-play-original")
            user.find(marker="output-play-original").click()
            assert only_element(user, "player").props["src"] != ""

        async for user, second in open_page(harness):
            assert second is not _first
            assert only_element(user, "player").props["src"] == ""
            with user:
                second.poll()
            await user.should_see(marker="job-bar")
            await user.should_see(marker=f"track-row-{track_id}")
            running = [item for item in harness.service.jobs() if item.job_id == job_id]
            assert len(running) == 1
            assert running[0].state is JobState.RUNNING
    finally:
        gate.set()
        assert await asyncio.to_thread(harness.runner.wait_idle, 10) is True


async def test_open_log_folder_calls_the_injected_opener(harness: Harness) -> None:
    async for user, _workspace_page in open_page(harness):
        await open_settings(user)
        user.find(marker="open-log-folder").click()

        assert harness.opener.calls == [harness.service.logs_dir()]
        assert harness.service.logs_dir().is_dir()


async def test_a_failing_log_opener_uses_the_logging_code(
    harness: Harness, spoken: list[tuple[str, bool]]
) -> None:
    harness.context.open_path = FailingOpener()
    async for user, _workspace_page in open_page(harness):
        await open_settings(user)
        user.find(marker="open-log-folder").click()

        await user.should_see("Couldn't open the log folder.")
        assert errors.LOGGING_OPEN_FAILED not in only_element(user, "settings-error").text
        assert errors.LOGGING_OPEN_FAILED in only_element(user, "settings-error-code").text
        assert spoken == [(formatting.copy_for(errors.LOGGING_OPEN_FAILED).sentence, True)]


async def test_storage_controls_clear_only_what_they_own(harness: Harness) -> None:
    harness.import_local_track()
    source = next(iter(harness.service.snapshot().tracks)).source
    live_dir = harness.paths.cache / "sources" / source.source_id
    orphan = harness.paths.cache / "sources" / "orphan"
    orphan.mkdir(parents=True)
    (orphan / "stale.wav").write_bytes(b"orphan")
    tmp = harness.paths.cache / "tmp" / "scratch"
    tmp.mkdir(parents=True)
    (tmp / "partial").write_bytes(b"partial")
    youtube = harness.paths.cache / "yt-dlp" / "scratch"
    youtube.mkdir(parents=True)
    (youtube / "download.part").write_bytes(b"partial")
    harness.service.settings.record_recent(
        source_id="recent-demo",
        title="Recent Song",
        origin=str(harness.root / "Recent Song.wav"),
    )

    assert live_dir.is_dir()

    async for user, _workspace_page in open_page(harness):
        await open_settings(user)
        await user.should_see(marker="settings-cache-size")
        await user.should_see(marker="settings-recent-size")

        user.find(marker="clear-cached-audio").click()

        assert live_dir.is_dir()
        assert not orphan.exists()
        assert not (tmp / "partial").exists()
        assert not youtube.exists()
        await user.should_see("Cleared")

        user.find(marker="clear-recent").click()

        assert harness.service.recent_files() == ()
        await user.should_see("Recent files cleared.")


async def test_storage_clears_are_disabled_while_a_job_runs(harness: Harness) -> None:
    """Cache clears are disabled while any Job runs."""
    source = harness.root / "Busy.wav"
    source.write_bytes(b"fake local audio")
    gate = harness.media.block_decoding()
    harness.service.import_local(source)
    assert await asyncio.to_thread(harness.media.decode_started.wait, 5) is True

    try:
        async for user, _workspace_page in open_page(harness):
            await open_settings(user)

            assert is_enabled(user, "clear-cached-audio") is False
            assert is_enabled(user, "clear-youtube-cache") is False
            assert is_enabled(user, "clear-recent") is True

            gate.set()
            assert await asyncio.to_thread(harness.runner.wait_idle, 10) is True
            await _wait_until_enabled(user, "clear-cached-audio")

            assert is_enabled(user, "clear-cached-audio") is True
            assert is_enabled(user, "clear-youtube-cache") is True
    finally:
        gate.set()
        harness.runner.wait_idle(10)


async def test_the_keyboard_shortcuts_switch_defaults_on_and_persists_off(
    harness: Harness,
) -> None:
    async for user, _workspace_page in open_page(harness):
        await open_settings(user)
        await user.should_see(marker="shortcuts-toggle")
        await user.should_see("Keyboard shortcuts")
        await user.should_not_see("Space plays and pauses")
        assert only_element(user, "shortcuts-toggle").value is True
        assert only_element(user, "shortcut-state").props["data-enabled"] == "true"

        user.find(marker="shortcuts-toggle").click()

        assert harness.service.keyboard_shortcuts_enabled() is False
        assert harness.settings.keyboard_shortcuts is False
        assert only_element(user, "shortcut-state").props["data-enabled"] == "false"

        user.find(marker="settings-close").click()
        await settle_ui()
        user.find(marker="open-settings").click()
        await user.should_see(marker="settings-dialog")
        assert only_element(user, "shortcuts-toggle").value is False


async def test_the_youtube_toggle_still_works_from_settings(harness: Harness) -> None:
    async for user, _workspace_page in open_page(harness):
        await open_settings(user)
        assert harness.service.youtube_enabled() is True

        user.find(marker="youtube-toggle").click()

        assert harness.service.youtube_enabled() is False
        user.find(marker="settings-close").click()
        await user.should_not_see(marker="youtube-row")


async def test_opening_one_dialog_closes_the_other(harness: Harness) -> None:
    async for user, workspace_page in open_page(harness):
        await open_settings(user)

        with user:
            workspace_page._open_about()

        await user.should_see(marker="about-dialog")
        await user.should_not_see(marker="settings-dialog")

        with user:
            workspace_page._open_settings("open-settings")

        await user.should_see(marker="settings-dialog")
        await user.should_not_see(marker="about-dialog")


async def test_playback_and_selection_survive_both_dialogs(harness: Harness) -> None:
    from nicegui import events

    harness.import_local_track()

    async for user, workspace_page in open_page(harness):
        track_id = harness.service.snapshot().tracks[0].track_id
        user.find(marker=f"track-row-{track_id}").click()
        await user.should_see(marker="output-play-original")
        user.find(marker="output-play-original").click()
        played = only_element(user, "player").props["src"]
        assert played != ""
        assert workspace_page._selected_id == track_id
        assert workspace_page._loaded_track_id == track_id
        assert workspace_page._is_playing is True

        # The player clock is page-owned too; a dialog must not reset it.
        assert workspace_page._player is not None
        assert workspace_page._client is not None
        workspace_page._on_time_update(
            events.GenericEventArguments(
                sender=workspace_page._player,
                client=workspace_page._client,
                args=42.5,
            )
        )
        assert workspace_page._position_s == 42.5

        await open_settings(user)
        user.find(marker="settings-close").click()
        assert only_element(user, "player").props["src"] == played
        await user.should_see(marker="track-detail")
        assert workspace_page._selected_id == track_id
        assert workspace_page._loaded_track_id == track_id
        assert workspace_page._is_playing is True
        assert workspace_page._position_s == 42.5

        await open_about(user)
        user.find(marker="about-close").click()
        assert only_element(user, "player").props["src"] == played
        await user.should_see(marker="track-detail")
        assert workspace_page._selected_id == track_id
        assert workspace_page._loaded_track_id == track_id
        assert workspace_page._is_playing is True
        assert workspace_page._position_s == 42.5
