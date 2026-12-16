"""Headless pins for the page-wide accessibility contract.

The harness observes structure rather than pixels: heading tags, landmark names,
accessible names, pressed and selected state, the focus-reveal stylesheet, and
the dialog configuration Quasar turns into a focus trap and Escape handling.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Iterator
from dataclasses import replace

import pytest
import test_mixer_flow as mixer_flow
import test_shortcuts_flow as shortcuts_flow
from media_fake import FakeMedia
from nicegui import ui
from settings_about_harness import (
    Harness as DialogHarness,
)
from settings_about_harness import (
    only_element,
    open_about,
    open_page,
    open_settings,
)

from stemforge import i18n
from stemforge.domain.progress import CodedText
from stemforge.jobs.models import JobKind, JobSnapshot, JobState
from stemforge.ui import page

pytestmark = pytest.mark.ui


@pytest.fixture
def dialog_harness(tmp_path) -> Iterator[DialogHarness]:
    item = DialogHarness(root=tmp_path)
    item.runner.start()
    try:
        yield item
    finally:
        item.runner.stop(timeout=10)


@pytest.fixture
def mixer_harness(tmp_path) -> mixer_flow.Harness:
    return mixer_flow.Harness(root=tmp_path, media=FakeMedia())


@pytest.fixture
def shortcut_harness(tmp_path) -> Iterator[shortcuts_flow.Harness]:
    item = shortcuts_flow.Harness(root=tmp_path, media=FakeMedia())
    item.runner.start()
    try:
        yield item
    finally:
        item.runner.stop(timeout=10)


def _headings(user, level: int) -> list:
    return sorted(
        (element for element in user.find(kind=ui.label).elements if element.tag == f"h{level}"),
        key=lambda element: element.id,
    )


def _open_dialogs(user) -> list:
    return [dialog for dialog in user.find(kind=ui.dialog).elements if dialog.value]


def _assert_modal_contract(dialog, title: str) -> None:
    """The half of the dialog contract the headless harness can see.

    Quasar owns the focus trap and the return of focus to the opener; neither has
    a headless probe. The attributes Quasar keys off are pinned instead: the
    modal role and name, and the absence of ``persistent`` so Escape and the
    backdrop still set ``value`` false, the close path the tests drive.
    """
    assert dialog.props["role"] == "dialog"
    assert dialog.props["aria-modal"] == "true"
    assert "persistent" not in dialog.props
    assert dialog.props["aria-label"] == title


def _marker_order(user) -> dict[str, int]:
    order: dict[str, int] = {}
    for index, element in enumerate(user.current_layout.descendants()):
        for marker in element._markers:
            order.setdefault(marker, index)
    return order


async def test_the_empty_page_has_one_h1_and_named_landmarks(dialog_harness) -> None:
    async for user, _workspace_page in open_page(dialog_harness):
        headings = _headings(user, 1)
        assert [element.text for element in headings] == [i18n.t("page.empty_title")]
        assert _headings(user, 2) == []

        rail = only_element(user, "rail")
        main = only_element(user, "main")
        assert rail.tag == "aside"
        assert rail.props["aria-label"] == i18n.t("page.rail_aria_label")
        assert main.tag == "main"
        assert main.props["aria-label"] == i18n.t("page.main_aria_label")

        dropzone = only_element(user, "dropzone")
        assert dropzone.props["role"] == "button"
        assert dropzone.props["tabindex"] == "0"
        assert dropzone.props["aria-label"] == i18n.t("page.import_audio")

        for button in user.find(kind=ui.button).elements:
            if button.text:
                continue
            assert button.props.get("aria-label"), f"{button} has no accessible name"


async def test_the_detail_nests_every_card_heading_under_the_track_title(
    mixer_harness,
) -> None:
    mixer_harness.add_separation()
    async for user, _workspace_page in mixer_flow._open_page(mixer_harness):
        await mixer_flow._select_track(user)

        assert [element.text for element in _headings(user, 1)] == ["Song"]
        assert [element.text for element in _headings(user, 2)] == [
            i18n.t("page.mixer_title"),
            i18n.t("pitch.title"),
            i18n.t("separation.title"),
            i18n.t("page.outputs_title"),
        ]
        assert [element.text for element in _headings(user, 3)] == [
            i18n.t("separation.model.title")
        ]
        assert [element.text for element in _headings(user, 4)] == [
            i18n.t("separation.model.details")
        ]

        order = _marker_order(user)
        assert order["track"] < order["transport"] < order["outputs"]
        assert order["outputs"] < order["job-slot"] < order["dialog-host"]


async def test_every_icon_only_control_names_its_action(mixer_harness) -> None:
    mixer_harness.add_separation()
    async for user, _workspace_page in mixer_flow._open_page(mixer_harness):
        await mixer_flow._select_track(user)

        assert only_element(user, "track-play").props["aria-label"] == "Play Song"
        assert only_element(user, "remove-track").props["aria-label"] == "Remove Song"
        assert only_element(user, "transport-play").props["aria-label"] == "Play"
        assert only_element(user, "detail-settings").props["aria-label"] == (
            i18n.t("page.open_settings_aria")
        )
        assert only_element(user, "detail-remove").props["aria-label"] == "Remove Song"
        assert only_element(user, "output-play-original").props["aria-label"] == ("Play Original")
        assert only_element(user, "output-export-original").props["aria-label"] == (
            "Export Original"
        )
        assert only_element(user, "seek").props["aria-label"] == (
            i18n.t("page.playback_position_aria_label")
        )
        assert only_element(user, "seek").props["aria-valuetext"]
        assert only_element(user, "mixer-gain-vocals").props["aria-valuetext"] == "0.0 dB"
        assert only_element(user, "pitch-speed").props["aria-valuetext"] == "100%"
        assert only_element(user, "pitch-speed-preset-100").props["aria-pressed"] == "true"
        assert only_element(user, "pitch-speed-preset-75").props["aria-pressed"] == "false"
        assert only_element(user, "separation-model-htdemucs").props["aria-pressed"] == "true"
        for slider in user.find(kind=ui.slider).elements:
            assert slider.props.get("aria-label"), f"{slider} has no accessible name"

        for button in user.find(kind=ui.button).elements:
            if button.text:
                continue
            assert button.props.get("aria-label"), f"{button} has no accessible name"


async def test_the_track_row_is_reachable_and_selectable_from_the_keyboard(
    mixer_harness,
) -> None:
    async for user, _workspace_page in mixer_flow._open_page(mixer_harness):
        row = only_element(user, f"track-row-{mixer_flow.TRACK_ID}")
        assert row.props["role"] == "button"
        assert row.props["tabindex"] == "0"

        user.find(marker=f"track-row-{mixer_flow.TRACK_ID}").trigger("keydown", "Enter")
        await asyncio.sleep(0)
        await user.should_see(marker="track-detail")
        assert only_element(user, f"track-row-{mixer_flow.TRACK_ID}").props["aria-current"] == (
            "true"
        )


async def test_output_versions_and_ab_sides_announce_the_selection(
    shortcut_harness,
) -> None:
    async for user, workspace_page in shortcuts_flow._open_page(shortcut_harness):
        track_id = await shortcuts_flow._import(shortcut_harness, user, workspace_page)
        source_id = shortcut_harness.service.snapshot().tracks[0].source_id
        render_key = shortcut_harness.add_render(source_id)

        with user:
            workspace_page._select_version(track_id, render_key)
        await asyncio.sleep(0)
        await user.should_see(marker=f"output-tab-{render_key}")

        assert only_element(user, "output-tabs").props["role"] == "group"
        assert only_element(user, "output-tabs").props["aria-label"] == (
            i18n.t("page.version_tabs_aria")
        )
        assert only_element(user, f"output-tab-{render_key}").props["aria-pressed"] == "true"
        assert only_element(user, "output-tab-original").props["aria-pressed"] == "false"
        assert only_element(user, "ab-preview").props["aria-pressed"] == "true"
        assert only_element(user, "ab-original").props["aria-pressed"] == "false"

        with user:
            workspace_page._select_version(track_id, "original")
        await asyncio.sleep(0)
        assert only_element(user, "ab-preview").props["aria-pressed"] == "false"
        assert only_element(user, "ab-original").props["aria-pressed"] == "true"


def test_the_page_keeps_tab_inside_the_topmost_open_dialog() -> None:
    """Quasar leaves the wrap Tab on the document body; the page trap owns that step."""
    script = page.DIALOG_FOCUS_TRAP_JS
    assert "window.sfDialogFocusTrap" in script
    assert 'role="dialog"' in script
    assert "aria-modal" in script
    assert "keydown" in script
    assert "Tab" in script


def test_the_shell_styles_reveal_focus_and_the_track_remove_control() -> None:
    css = page.SHELL_CSS
    assert ".sf-track:focus-within .sf-track-remove" in css
    assert ".sf-track-remove:focus-visible" in css
    assert ".q-btn:not(.disabled):focus-visible" in css
    assert ".sf-track-hit:focus-visible" in css
    assert ".sf-recent-hit:focus-visible" in css
    assert ".sf-dropzone:focus-visible" in css


async def test_the_shell_keeps_the_visual_tab_order(dialog_harness) -> None:
    async for user, _workspace_page in open_page(dialog_harness):
        order = _marker_order(user)
        assert (
            order["rail"]
            < order["main"]
            < order["empty-state"]
            < order["job-slot"]
            < order["dialog-host"]
        )


async def test_settings_is_a_named_dismissible_dialog_with_nested_headings(
    dialog_harness,
) -> None:
    async for user, _workspace_page in open_page(dialog_harness):
        await open_settings(user)

        dialogs = _open_dialogs(user)
        assert len(dialogs) == 1
        _assert_modal_contract(dialogs[0], i18n.t("settings.title"))

        card = only_element(user, "settings-dialog")
        titles = [element for element in card.descendants() if element.tag == "h2"]
        sections = [element for element in card.descendants() if element.tag == "h3"]
        assert [element.text for element in titles] == [i18n.t("settings.title")]
        assert [element.text for element in sections] == [
            i18n.t("settings.storage"),
            i18n.t("settings.separation_models.section"),
            i18n.t("settings.behaviour"),
            i18n.t("settings.export.section"),
            i18n.t("settings.support"),
        ]
        assert [element.text for element in _headings(user, 4)] == [
            i18n.t("settings.export.preview_title")
        ]

        for switch in user.find(kind=ui.switch).elements:
            assert switch.props.get("aria-label"), f"{switch} has no accessible name"
        for selection in user.find(kind=ui.select).elements:
            assert selection.props.get("aria-label"), f"{selection} has no accessible name"
        for field in user.find(kind=ui.input).elements:
            assert field.props.get("aria-label"), f"{field} has no accessible name"

        with user:
            dialogs[0].value = False
        await asyncio.sleep(0)
        assert _open_dialogs(user) == []


async def test_about_is_a_named_dismissible_dialog_with_nested_headings(
    dialog_harness,
) -> None:
    async for user, _workspace_page in open_page(dialog_harness):
        await open_about(user)

        dialogs = _open_dialogs(user)
        assert len(dialogs) == 1
        _assert_modal_contract(dialogs[0], i18n.t("about.title"))

        card = only_element(user, "about-dialog")
        assert [element.text for element in card.descendants() if element.tag == "h2"] == [
            i18n.t("about.title")
        ]
        assert [element.text for element in card.descendants() if element.tag == "h3"] == [
            i18n.t("about.app"),
            i18n.t("about.separation_models"),
        ]


async def test_the_shortcuts_dialog_is_named_and_returns_on_escape(dialog_harness) -> None:
    async for user, _workspace_page in open_page(dialog_harness):
        user.find(marker="open-shortcuts").click()
        await user.should_see(marker="shortcuts-dialog")

        dialogs = _open_dialogs(user)
        assert len(dialogs) == 1
        _assert_modal_contract(dialogs[0], i18n.t("shortcut.title"))

        card = only_element(user, "shortcuts-dialog")
        assert [element.text for element in card.descendants() if element.tag == "h2"] == [
            i18n.t("shortcut.title")
        ]
        assert [element.text for element in card.descendants() if element.tag == "h3"] == [
            i18n.t("shortcut.group.transport"),
            i18n.t("shortcut.group.outputs"),
            i18n.t("shortcut.group.mixer"),
            i18n.t("shortcut.group.help"),
        ]

        with user:
            dialogs[0].value = False
        await asyncio.sleep(0)
        assert _open_dialogs(user) == []

        user.find(marker="open-shortcuts").click()
        await user.should_see(marker="shortcuts-dialog")
        assert only_element(user, "shortcuts-dialog").visible


async def test_a_quoted_track_title_stays_literal_in_every_accessible_name(
    dialog_harness,
) -> None:
    dialog_harness.import_local_track('Don\'t "Stop".wav')
    title = 'Don\'t "Stop"'
    async for user, _workspace_page in open_page(dialog_harness):
        user.find(marker="track-row").click()
        await user.should_see(marker="track-detail")

        assert only_element(user, "remove-track").props["aria-label"] == f"Remove {title}"
        user.find(marker="detail-remove").click()
        await user.should_see(marker="remove-dialog")

        dialogs = _open_dialogs(user)
        assert dialogs[0].props["aria-label"] == i18n.t("page.remove_track_title", title=title)


async def test_the_remove_dialog_names_itself_with_the_track(dialog_harness) -> None:
    dialog_harness.import_local_track("Local Song.wav")
    async for user, _workspace_page in open_page(dialog_harness):
        user.find(marker="track-row").click()
        await user.should_see(marker="track-detail")
        user.find(marker="detail-remove").click()
        await user.should_see(marker="remove-dialog")

        title = i18n.t("page.remove_track_title", title="Local Song")
        dialogs = _open_dialogs(user)
        assert len(dialogs) == 1
        _assert_modal_contract(dialogs[0], title)
        card = only_element(user, "remove-dialog")
        assert [element.text for element in card.descendants() if element.tag == "h2"] == [title]


async def test_the_export_sheet_names_itself_and_its_heading(dialog_harness) -> None:
    dialog_harness.import_local_track()
    async for user, _workspace_page in open_page(dialog_harness):
        user.find(marker="track-row").click()
        await user.should_see(marker="track-detail")
        user.find(marker="export-action").click()
        await user.should_see(marker="export-sheet")

        dialogs = _open_dialogs(user)
        assert len(dialogs) == 1
        _assert_modal_contract(dialogs[0], i18n.t("export.title"))

        card = only_element(user, "export-sheet")
        assert [element.text for element in card.descendants() if element.tag == "h2"] == [
            i18n.t("export.title")
        ]
        for checkbox in user.find(kind=ui.checkbox).elements:
            assert checkbox.text or checkbox.props.get("aria-label")
        for row in user.find(kind=ui.element).elements:
            if row.props.get("role") == "radio":
                assert row.props.get("aria-label"), f"{row} has no accessible name"


async def test_the_job_status_region_exists_before_a_job_and_is_polite(
    dialog_harness,
) -> None:
    async for user, _workspace_page in open_page(dialog_harness):
        region = only_element(user, "job-status-region")
        assert region.props["role"] == "status"
        assert region.props["aria-live"] == "polite"
        assert region.props["aria-atomic"] == "true"
        assert "sf-sr-only" in region.classes
        assert only_element(user, "job-status").text == ""


async def test_the_job_status_region_speaks_start_and_each_stage_once(
    dialog_harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    async for user, workspace_page in open_page(dialog_harness):
        jobs: list[JobSnapshot] = []
        monkeypatch.setattr(dialog_harness.service, "jobs", lambda current=jobs: tuple(current))
        label = i18n.t("page.job.importing")
        probing = JobSnapshot(
            job_id="job-announce",
            kind=JobKind.IMPORT_LOCAL,
            state=JobState.RUNNING,
            progress=0.0,
            stage=CodedText("Probing", code="job.stage.import.probing"),
        )
        jobs.append(probing)
        with user:
            workspace_page.poll()
        start = i18n.t("page.job.announce_start", label=label)
        assert only_element(user, "job-status").text == start

        # A percentage tick is not speech.
        jobs[:] = [replace(probing, progress=0.64)]
        with user:
            workspace_page.poll()
        assert only_element(user, "job-status").text == start

        decoding = replace(
            probing,
            progress=0.7,
            stage=CodedText("Decoding", code="job.stage.import.decoding"),
        )
        jobs[:] = [decoding]
        with user:
            workspace_page.poll()
        assert only_element(user, "job-status").text == i18n.t(
            "page.job.stage", label=label, stage="Decoding"
        )

        # The same stage again stays silent.
        jobs[:] = [replace(decoding, progress=0.9)]
        with user:
            workspace_page.poll()
        assert only_element(user, "job-status").text == i18n.t(
            "page.job.stage", label=label, stage="Decoding"
        )

        # A finished Job belongs to the alert toast; the polite region clears
        # instead of speaking the failure a second time.
        jobs[:] = [
            replace(
                decoding,
                state=JobState.FAILED,
                error_code="import.file_unavailable",
            )
        ]
        with user:
            workspace_page.poll()
        assert only_element(user, "job-status").text == ""


def test_reduced_motion_suppresses_the_playhead_and_overlay_transitions() -> None:
    css = page.SHELL_CSS
    marker = "@media (prefers-reduced-motion: reduce)"
    assert marker in css
    block = css.split(marker, 1)[1]
    for selector in (
        ".sf-waveform-played",
        ".sf-waveform-playhead",
        ".q-dialog__inner",
        ".q-dialog__backdrop",
    ):
        assert selector in block, f"{selector} must stop moving under reduced motion"
    assert "transition: none" in block
    assert "animation: none" in block
    assert ".q-ripple" not in block
    assert "outline" not in block


def test_the_missing_and_off_recent_rows_use_a_non_opacity_treatment() -> None:
    css = page.SHELL_CSS
    assert not re.search(
        r"\.sf-recent-row\.is-(?:missing|off)\s*\{[^}]*opacity",
        css,
    ), "the unavailable recent row must not fade its text below AA"
    assert ".sf-recent-row.is-missing .sf-recent-title" in css
    assert ".sf-recent-row.is-off .sf-recent-title" in css
    assert ".sf-recent-row.is-missing .sf-recent-meta { color: var(--bad-dim); }" in css
    assert ".sf-recent-row.is-off .sf-recent-meta { color: var(--warn); }" in css


async def test_a_missing_recent_row_names_retry_and_stays_a_button(
    dialog_harness,
) -> None:
    dialog_harness.import_local_track("Gone.wav")
    (dialog_harness.root / "Gone.wav").unlink()
    async for user, _workspace_page in open_page(dialog_harness):
        source_id = dialog_harness.service.recent_files()[0].source_id
        assert "is-missing" in only_element(user, f"recent-{source_id}").classes
        assert only_element(user, f"recent-meta-{source_id}").text == i18n.t(
            "page.recent_missing_retry"
        )

        hit = only_element(user, "recent-row")
        assert hit.props["role"] == "button"
        assert hit.props["tabindex"] == "0"

        user.find(marker="recent-row").click()
        await user.should_see(marker="import-error")
