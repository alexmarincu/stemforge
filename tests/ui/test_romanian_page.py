"""The Romanian page-render smoke test: main screen, About, and Export."""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import pytest
from media_fake import FakeMedia
from nicegui import app
from nicegui.testing.user_simulation import user_simulation

from stemforge import i18n
from stemforge.application import ServiceEngines, WorkspaceService
from stemforge.artifacts import ArtifactStore
from stemforge.integration.dialogs import normalize_selected_paths
from stemforge.jobs.runner import JobRunner
from stemforge.platform import preflight
from stemforge.platform.paths import AppPaths
from stemforge.settings import SettingsStore
from stemforge.ui import page

pytestmark = pytest.mark.ui

FOUR_STEMS = ("vocals", "drums", "bass", "other")


class FakeDialog:
    def __init__(self, selections: Sequence[Sequence[str]] = ()) -> None:
        self._selections = [tuple(item) for item in selections]

    async def choose_audio_files(self) -> tuple[Path, ...]:
        if not self._selections:
            return ()
        return normalize_selected_paths(self._selections.pop(0))


@dataclass
class Harness:
    root: Path
    paths: AppPaths = field(init=False)
    settings: SettingsStore = field(init=False)
    runner: JobRunner = field(init=False)
    artifacts: ArtifactStore = field(init=False)
    service: WorkspaceService = field(init=False)
    media: FakeMedia = field(default_factory=FakeMedia)
    dialog: FakeDialog = field(default_factory=FakeDialog)
    context: page.UiContext = field(init=False)

    def __post_init__(self) -> None:
        self.paths = AppPaths.for_home(self.root / "home").ensure()
        self.settings = SettingsStore(self.paths)
        self.runner = JobRunner(paths=self.paths)
        self.artifacts = ArtifactStore(self.paths)
        self.service = WorkspaceService(
            self.settings,
            paths=self.paths,
            artifacts=self.artifacts,
            runner=self.runner,
            engines=ServiceEngines(media=self.media),
        )
        self.context = page.UiContext(
            service=self.service,
            dialogs=self.dialog,
        )

    def source_file(self, name: str) -> Path:
        path = self.root / name
        path.write_bytes(b"fake audio for " + name.encode())
        return path

    def add_render(
        self,
        source_id: str,
        *,
        semitones: int = 3,
        speed_percent: int = 100,
    ) -> str:
        """Commit a real master Render so its Romanian labels are rendered."""
        key = f"ro-render-{source_id[:8]}-{semitones}"
        if speed_percent != 100:
            key += f"-s{speed_percent}"
        staging = self.artifacts.stage("ro-render")
        payload = b"render preview bytes"
        (staging / "original_preview.mp3").write_bytes(payload)
        manifest: Mapping[str, object] = {
            "schema_version": 2,
            "kind": "render",
            "render_key": key,
            "source_id": source_id,
            "created_at": datetime.now(UTC).isoformat(),
            "semitones": semitones,
            "speed_percent": speed_percent,
            "scope": "original",
            "gain_db": 0.0,
            "files": [
                {
                    "path": "original_preview.mp3",
                    "role": "original_preview",
                    "size": len(payload),
                    "sha256": hashlib.sha256(payload).hexdigest(),
                }
            ],
        }
        self.artifacts.commit_render(staging, key, manifest)
        return key

    def add_separation(self, source_id: str, *, stems: Sequence[str] = FOUR_STEMS) -> None:
        """Commit real Stem masters so the Romanian Mixer card can render."""
        staging = self.artifacts.stage("ro-separation")
        files: list[Mapping[str, object]] = []
        for role in (*stems, "instrumental"):
            data = f"ro-{source_id}-{role}-master".encode()
            (staging / f"{role}.wav").write_bytes(data)
            files.append(
                {
                    "path": f"{role}.wav",
                    "role": role,
                    "size": len(data),
                    "sha256": hashlib.sha256(data).hexdigest(),
                }
            )
            preview = f"ro-{source_id}-{role}-preview".encode()
            (staging / f"{role}_preview.mp3").write_bytes(preview)
            files.append(
                {
                    "path": f"{role}_preview.mp3",
                    "role": f"{role}_preview",
                    "size": len(preview),
                    "sha256": hashlib.sha256(preview).hexdigest(),
                }
            )
        self.artifacts.commit_separation(
            staging,
            source_id,
            {
                "schema_version": 1,
                "kind": "separation",
                "source_id": source_id,
                "stems": list(stems),
                "files": files,
            },
        )


@pytest.fixture
def harness(tmp_path: Path) -> Iterator[Harness]:
    item = Harness(root=tmp_path)
    item.runner.start()
    try:
        yield item
    finally:
        item.runner.stop(timeout=10)


async def _open_page(harness: Harness):
    built: list[page.WorkspacePage] = []

    def root() -> None:
        workspace_page = page.build_page(harness.context)
        built.append(workspace_page)
        workspace_page.build()

    simulation = user_simulation(root=root)
    user = await simulation.__aenter__()
    try:
        await user.open("/")
        assert built
        yield user, built[0]
    finally:
        await simulation.__aexit__(None, None, None)


def _only(user, marker: str):
    elements = list(user.find(marker=marker).elements)
    assert len(elements) == 1, f"expected exactly one {marker}, found {len(elements)}"
    return elements[0]


async def _finish_jobs(harness: Harness, user, workspace_page: page.WorkspacePage) -> None:
    for _ in range(300):
        if harness.runner.jobs():
            break
        await asyncio.sleep(0.01)
    assert await asyncio.to_thread(harness.runner.wait_idle, 10) is True
    with user:
        workspace_page.poll()


async def test_the_resource_warning_keeps_the_english_report_body_in_romanian(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness.context.preflight = preflight.PreflightReport(
        checks=(
            preflight.CheckResult(
                name=preflight.CHECK_RESOURCES,
                status=preflight.STATUS_WARN,
                message="This computer has 4.0 GB of RAM.",
                fatal=False,
            ),
        ),
        fail_on_degraded=False,
    )
    monkeypatch.setattr(i18n, "system_locale", lambda: "ro_RO.UTF-8")
    assert i18n.set_language("system", system_locale="ro_RO.UTF-8") == "ro"

    async for user, _workspace_page in _open_page(harness):
        await user.should_see(marker="resource-banner")
        await user.should_see("This computer has 4.0 GB of RAM.")
        assert _only(user, "resource-dismiss").text == i18n.t("common.close")


async def test_the_romanian_page_covers_the_main_screen_about_and_export(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(i18n, "system_locale", lambda: "ro_RO.UTF-8")
    assert i18n.set_language("system", system_locale="ro_RO.UTF-8") == "ro"
    app.config.language = i18n.framework_language(i18n.language())

    async for user, workspace_page in _open_page(harness):
        await user.should_see("Importă o piesă")
        await user.should_see(marker="dropzone")
        await user.should_see(
            "Trage un fișier local sau importă de pe YouTube. Totul rulează pe această mașină."
        )

        user.find(marker="open-settings").click()
        await user.should_see("Setări")
        await user.should_see("Stocare")
        await user.should_see("Comportament")
        await user.should_see("Export")
        await user.should_see("Asistență")
        await user.should_see("Limbă")
        await user.should_see("Șablon nume fișier export")
        assert _only(user, "export-template-tokens").text == (
            "{track}, {output}, {version}, {pitch}, {speed}, {section}"
        )
        assert _only(user, "export-template-reset").text == "Resetează la valoarea implicită"
        assert _only(user, "export-template-preview-stem").text == "Piesă exemplu - Vocals"
        assert _only(user, "export-template-preview-label-shifted_speed_stem").text == (
            "Stem transpus și încetinit"
        )
        assert _only(user, "language-hint").text == "Modificările se aplică imediat."
        select = _only(user, "language-select")
        assert select.value == "system"
        assert select.options["system"] == "Sistem (Română)"
        assert select.options["en"] == "English"
        assert select.options["ro"] == "Română"
        user.find(marker="settings-close").click()

        user.find(marker="open-about").click()
        await user.should_see("Despre")
        await user.should_see(marker="about-licence-authoritative")
        assert _only(user, "about-licence-authoritative").text == (
            "Versiunile în engleză ale fișierelor de licență sunt autoritative."
        )
        await user.should_see(marker="about-translation-credit")
        assert _only(user, "about-translation-credit").text == (
            "Traducere în română: StemForge contributors."
        )
        user.find(marker="about-close").click()

        harness.media.fail_probe = True
        harness.dialog._selections = [(str(harness.source_file("Broken.wav")),)]
        user.find(marker="add-audio").click()
        await _finish_jobs(harness, user, workspace_page)
        await user.should_see(marker="import-error")
        await user.should_see(
            "StemForge nu poate citi fișierul. Este deteriorat sau într-un format neacceptat."
        )

        harness.media.fail_probe = False
        gate = harness.media.block_decoding()
        harness.dialog._selections = [(str(harness.source_file("Song.wav")),)]
        user.find(marker="add-audio").click()
        assert await asyncio.to_thread(harness.media.decode_started.wait, 5) is True
        with user:
            workspace_page.poll()
        await user.should_see(marker="job-bar")
        assert _only(user, "job-stage").text.startswith("Se importă")
        gate.set()
        await _finish_jobs(harness, user, workspace_page)

        track = harness.service.snapshot().tracks[0]
        await user.should_see(marker=f"track-row-{track.track_id}")
        user.find(marker=f"track-row-{track.track_id}").click()
        await user.should_see("Transpunere și viteză")
        await user.should_see(marker="section-row")
        await user.should_see("Secțiune")
        assert _only(user, "section-label-in").text == "Început"
        assert _only(user, "section-label-out").text == "Sfârșit"
        assert _only(user, "section-length-label").text == "Durată"
        assert _only(user, "section-clear").text == "Șterge"
        assert _only(user, "section-export").text == "Export secțiune"
        assert _only(user, "waveform-handle-in").props["aria-label"] == (
            "Mâner pentru începutul secțiunii"
        )
        user.find(marker="section-in").trigger("change", "0:10.000")
        await asyncio.sleep(0)
        user.find(marker="section-out").trigger("change", "0:20.000")
        await asyncio.sleep(0)
        user.find(marker="section-export").click()
        await user.should_see(marker="export-sheet")
        await user.should_see("Export secțiune")
        assert _only(user, "export-source-label").text == "Original"
        assert _only(user, "export-section-in").text == "0:10.000"
        assert _only(user, "export-section-out").text == "0:20.000"
        user.find(marker="export-cancel").click()
        await user.should_not_see(marker="export-sheet")
        assert _only(user, "pitch-speed-label").text == "Viteză"
        assert _only(user, "pitch-speed-value").text == "100%"
        await user.should_see("Setează transpunerea sau viteza pentru a randa un set nou.")
        user.find(marker="pitch-speed-preset-90").click()
        await asyncio.sleep(0)
        assert _only(user, "pitch-speed-value").text == "90%"
        assert _only(user, "pitch-primary").text == "Randează 90%"
        user.find(marker="pitch-speed-preset-100").click()
        await asyncio.sleep(0)
        user.find(marker="export-action").click()

        await user.should_see(marker="export-sheet")
        for label in (
            "Format",
            "Nume fișier",
            "Salvează în",
            "Fișier importat",
            "Salvează fișierul importat…",
        ):
            await user.should_see(label)
        assert _only(user, "export-source-label").text == "Original"


async def test_the_romanian_render_versions_compose_their_pair_labels(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(i18n, "system_locale", lambda: "ro_RO.UTF-8")
    assert i18n.set_language("system", system_locale="ro_RO.UTF-8") == "ro"
    app.config.language = i18n.framework_language(i18n.language())

    async for user, workspace_page in _open_page(harness):
        harness.dialog._selections = [(str(harness.source_file("Song.wav")),)]
        user.find(marker="add-audio").click()
        await _finish_jobs(harness, user, workspace_page)
        track = harness.service.snapshot().tracks[0]

        pitched = harness.add_render(track.source_id, semitones=3, speed_percent=90)
        slowed = harness.add_render(track.source_id, semitones=0, speed_percent=90)
        with user:
            workspace_page.poll()
        await user.should_see(marker=f"track-row-{track.track_id}")
        user.find(marker=f"track-row-{track.track_id}").click()
        await user.should_see(marker=f"output-tab-{slowed}")

        assert _only(user, f"output-tab-{pitched}").text == "+3 · 90%"
        assert _only(user, f"output-tab-{slowed}").text == "90%"

        user.find(marker=f"output-tab-{pitched}").click()
        await asyncio.sleep(0)
        assert _only(user, "now-playing").text == "Master · +3 · 90%"
        assert _only(user, "output-label-master").text == "Master"
        assert {item.text for item in user.find(marker="output-badge-master").elements} == {
            "+3",
            "90%",
        }

        user.find(marker=f"output-tab-{slowed}").click()
        await asyncio.sleep(0)
        assert _only(user, "now-playing").text == "Master · 90%"
        assert {item.text for item in user.find(marker="output-badge-master").elements} == {"90%"}


async def test_the_romanian_mixer_renders_its_terms_and_accessible_names(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(i18n, "system_locale", lambda: "ro_RO.UTF-8")
    assert i18n.set_language("system", system_locale="ro_RO.UTF-8") == "ro"
    app.config.language = i18n.framework_language(i18n.language())

    async for user, workspace_page in _open_page(harness):
        harness.dialog._selections = [(str(harness.source_file("Song.wav")),)]
        user.find(marker="add-audio").click()
        await _finish_jobs(harness, user, workspace_page)
        track = harness.service.snapshot().tracks[0]
        harness.add_separation(track.source_id)

        await user.should_see(marker=f"track-row-{track.track_id}")
        user.find(marker=f"track-row-{track.track_id}").click()
        await user.should_see(marker="mixer-card")

        assert _only(user, "mixer-reset").text == "Resetează"
        assert _only(user, "mixer-toggle").text == "Mixer"
        assert _only(user, "seek").props["aria-label"] == "Poziția de redare"
        for role, stem in (
            ("vocals", "Voci"),
            ("drums", "Tobe"),
            ("bass", "Bas"),
            ("other", "Altele"),
        ):
            assert _only(user, f"mixer-mute-{role}").props["aria-label"] == f"Mut {stem}"
            assert _only(user, f"mixer-solo-{role}").props["aria-label"] == f"Solo {stem}"
            assert _only(user, f"mixer-gain-{role}").props["aria-label"] == (
                f"Câștig Mixer pentru {stem}"
            )
            assert _only(user, f"mixer-db-{role}").props["aria-label"] == (
                f"Câștig Mixer pentru {stem}"
            )
            assert _only(user, f"mixer-db-{role}").text == "0.0 dB"

        action = _only(user, "mixer-export")
        assert action.text == "Export mixdown"
        assert action.props["aria-label"] == "Export mixdown"
        assert i18n.t("export.mixdown.title") == "Export mixdown"
        assert i18n.t("export.mixdown.balance") == "Echilibrul Mixer"
        assert i18n.t("page.mixer_clipping") == "Saturație"
        assert "limitat" not in i18n.t("export.mixdown.clipping").lower()

        user.find(marker="mixer-export").click()
        await user.should_see(marker="export-sheet")
        await user.should_see(content="Export mixdown")
        await user.should_see(content="Echilibrul Mixer")
        assert _only(user, "export-mixdown-version").text == "Original"
        assert _only(user, "export-default-name").text == "Song - Mixdown.wav"
        assert _only(user, "export-mixdown-gain-vocals").text == "0.0 dB"
        assert _only(user, "export-format-wav24").props["aria-label"] == (
            "Format de export: WAV 24-bit"
        )
        assert _only(user, "export-cancel").props["aria-label"] == "Anulează"
        assert _only(user, "export-confirm").props["aria-label"] == "Exportă"

        user.find(marker="export-cancel").click()
        await user.should_not_see(marker="export-sheet", retries=20)
        for role in FOUR_STEMS:
            user.find(marker=f"mixer-mute-{role}").click()
            await asyncio.sleep(0)
        user.find(marker="mixer-export").click()
        await user.should_see(marker="export-sheet")
        assert _only(user, "export-mixdown-nothing-audible").text == "Nimic nu este audibil"
        assert _only(user, "export-confirm").enabled is False
