"""Headless tests for the About dialog and its licence surface.

The OS file manager is an injected seam: every test here uses a scripted opener,
so no test can launch ``xdg-open`` or Explorer. The licence paths resolve from
the Bundle root, and a missing tree is a coded message rather than a traceback.
About exposes the licence, notices, source offer, and licences folder; Settings
does not.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from settings_about_harness import (
    FailingOpener,
    Harness,
    only_element,
    open_about,
    open_page,
)

from stemforge import __version__, errors, i18n
from stemforge.ui import formatting

pytestmark = pytest.mark.ui

MISSING_HEADLINE = "The licence files are missing from this installation."


@pytest.fixture(autouse=True)
def _no_network(no_external_network: None) -> None:
    """The About dialog must work offline."""


@pytest.fixture
def harness(tmp_path: Path) -> Iterator[Harness]:
    item = Harness(root=tmp_path)
    item.runner.start()
    try:
        yield item
    finally:
        item.runner.stop(timeout=10)


async def test_about_shows_version_licence_notices_and_source_offer(harness: Harness) -> None:
    async for user, _workspace_page in open_page(harness):
        await open_about(user)

        await user.should_see("About")
        await user.should_see(marker="about-app-mark")
        await user.should_see(marker="about-version")
        await user.should_see(f"StemForge {__version__}")
        await user.should_see(marker="about-ytdlp-version")
        await user.should_see(marker="about-ytdlp-ejs-version")
        await user.should_see(marker="about-deno-version")
        assert only_element(user, "about-ytdlp-version").text
        assert only_element(user, "about-ytdlp-ejs-version").text
        assert only_element(user, "about-deno-version").text == "2.9.8"
        await user.should_see(i18n.t("about.bundled_tools"))
        await user.should_see("GPL-3.0-only")
        await user.should_see(i18n.t("about.notices"))
        await user.should_see(i18n.t("about.source"))
        await user.should_see(marker="about-open-licences")
        await user.should_see(i18n.t("about.open_licences"))
        await user.should_see(marker="about-separation-models")
        await user.should_see("Standard")
        await user.should_see("Fine-tuned")
        await user.should_see("Six stems")
        assert only_element(user, "about-model-htdemucs").text == ("htdemucs · 4 stems · 84 MB")
        assert only_element(user, "about-model-htdemucs_ft").text == (
            "htdemucs_ft · 4 stems · 336 MB"
        )
        assert only_element(user, "about-model-htdemucs_6s").text == (
            "htdemucs_6s · 6 stems · 55 MB"
        )
        assert only_element(user, "about-weights-note").text == i18n.t("about.weights_note")
        assert "no licence is granted" in only_element(user, "about-weights-note").text
        assert only_element(user, "about-licence-authoritative").text == i18n.t(
            "about.licence_authoritative"
        )
        assert only_element(user, "about-translation-credit").text == i18n.t(
            "about.translation_credit"
        )
        assert harness.service.licence_files().complete is True

        # The operational controls stay in Settings.
        await user.should_not_see(marker="clear-cached-audio")
        await user.should_not_see(marker="settings-copy-diagnostics")
        await user.should_not_see(marker="language-select")
        for marker in (
            "settings-separation-models",
            "settings-model-weights-total",
            "settings-model-download-htdemucs",
            "settings-model-remove-htdemucs",
            "settings-model-consent-dialog",
            "settings-model-remove-dialog",
        ):
            await user.should_not_see(marker=marker)


async def test_about_opens_without_opening_settings_first(harness: Harness) -> None:
    async for user, _workspace_page in open_page(harness):
        await open_about(user)
        await user.should_see(marker="about-dialog")
        await user.should_not_see(marker="settings-dialog")


async def test_open_licences_folder_calls_the_injected_opener(harness: Harness) -> None:
    async for user, _workspace_page in open_page(harness):
        await open_about(user)
        expected = harness.service.licence_files().licenses_dir

        user.find(marker="about-open-licences").click()

        assert harness.opener.calls == [expected]
        assert expected.is_dir()
        assert (expected / "README.md").is_file()


async def test_missing_tree_shows_the_coded_fallback_and_never_opens(
    tmp_path: Path,
) -> None:
    item = Harness(root=tmp_path, bundle_root=tmp_path / "absent-bundle")
    item.runner.start()
    try:
        async for user, _workspace_page in open_page(item):
            await open_about(user)

            await user.should_see(MISSING_HEADLINE)
            user.find(marker="about-open-licences").click()

            assert item.opener.calls == []
            await user.should_see(MISSING_HEADLINE)
            assert item.service.licence_files().complete is False
    finally:
        item.runner.stop(timeout=10)


async def test_a_failing_opener_is_a_coded_message_not_a_traceback(
    harness: Harness, spoken: list[tuple[str, bool]]
) -> None:
    harness.context.open_path = FailingOpener()
    async for user, _workspace_page in open_page(harness):
        await open_about(user)
        user.find(marker="about-open-licences").click()

        await user.should_see("Couldn't open the licences folder.")
        assert spoken == [(formatting.copy_for(errors.LICENSING_OPEN_FAILED).sentence, True)]


async def test_documents_open_as_safe_plain_text(harness: Harness) -> None:
    async for user, _workspace_page in open_page(harness):
        await open_about(user)

        user.find(marker="about-view-notices").click()
        await user.should_see(marker="about-document")
        await user.should_see("FFmpeg")
        user.find(marker="about-document-close").click()

        user.find(marker="about-view-source").click()
        await user.should_see("Corresponding source offer")
        user.find(marker="about-document-close").click()

        user.find(marker="about-view-licence").click()
        await user.should_see("GNU GENERAL PUBLIC LICENSE")
        user.find(marker="about-document-close").click()
