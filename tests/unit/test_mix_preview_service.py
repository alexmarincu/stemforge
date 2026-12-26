"""The Mixer preview target: Stems resolve to one temporary lossless mix.

The service reads the active Output version's Stem masters (never a preview),
renders off the caller's thread, and reports a target the page polls. These
tests pin resolution, the temporary file, and the latest-wins lifecycle.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Collection, Mapping, Sequence
from pathlib import Path

import pytest
from tests.unit.artifact_fixtures import commit_source as _commit_source
from tests.unit.artifact_fixtures import file_entry as _entry

from warblekit import errors
from warblekit.application.collaborators.mix import MixPreviewService
from warblekit.application.state import WorkspaceState
from warblekit.application.views import (
    MixerChannelState,
    MixerState,
    MixPreviewTarget,
)
from warblekit.artifacts import ArtifactStore
from warblekit.domain.cancellation import CancelToken
from warblekit.domain.models import OriginKind, Source, SourceMetadata, Track
from warblekit.domain.roles import ALL_STEM_ROLES
from warblekit.engines.media import MixFormat, MixResult, StemMixInput
from warblekit.errors import WarblekitError
from warblekit.platform.paths import AppPaths

pytestmark = pytest.mark.unit

SOURCE_ID = "source-mix"
TRACK_ID = "track-mix"
FOUR_STEMS = ("vocals", "drums", "bass", "other")
SIX_STEMS = (*FOUR_STEMS, "guitar", "piano")


@pytest.fixture(autouse=True)
def _ample_free_space(monkeypatch: pytest.MonkeyPatch) -> None:
    """The service's free-space check is pinned by its own test, not the host disk."""
    monkeypatch.setattr(
        "warblekit.application.collaborators.mix.require_free_space",
        lambda *_args, **_kwargs: None,
    )


class _MixMedia:
    """A MediaTool double that records the mix and writes the requested file."""

    def __init__(self, *, peak_dbfs: float = -3.0, fmt: MixFormat = MixFormat.FLAC) -> None:
        self.peak_dbfs = peak_dbfs
        self.fmt = fmt
        self.calls: list[tuple[tuple[StemMixInput, ...], Path, float, MixFormat]] = []
        self.gate: threading.Event | None = None
        self.started = threading.Event()

    def mix_stems(
        self,
        stems: Sequence[StemMixInput],
        dst: Path,
        *,
        presentation_gain_db: float,
        deferred_gain_db: float = 0.0,
        fmt: MixFormat = MixFormat.FLAC,
        cancel: CancelToken,
        log: logging.Logger,
    ) -> MixResult:
        del log, deferred_gain_db
        cancel.check()
        self.calls.append((tuple(stems), dst, presentation_gain_db, fmt))
        self.started.set()
        if self.gate is not None:
            self.gate.wait(timeout=10)
        cancel.check()
        target = dst if dst.suffix.lower() == self.fmt.suffix else dst.with_suffix(self.fmt.suffix)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"mix:" + b"|".join(stem.master.read_bytes() for stem in stems))
        return MixResult(path=target, format=self.fmt, peak_dbfs=self.peak_dbfs)


def _deps(tmp_path: Path) -> tuple[ArtifactStore, WorkspaceState, Track]:
    paths = AppPaths.for_home(tmp_path / "home").ensure()
    store = ArtifactStore(paths)
    source = _commit_source(store, SOURCE_ID)
    preview = source.path_for("preview")
    assert preview is not None
    workspace = WorkspaceState()
    track = Track(
        track_id=TRACK_ID,
        source=Source(
            source_id=SOURCE_ID,
            origin="/music/song.wav",
            origin_kind=OriginKind.FILE,
            metadata=SourceMetadata(title="Song", duration_s=180.0),
            preview_path=preview,
        ),
        title="Song",
    )
    workspace.add_track(track)
    return store, workspace, track


def _commit_separation(
    store: ArtifactStore,
    *,
    version: str = "v1",
    stems: Collection[str] = FOUR_STEMS,
    gain_db: float = 0.0,
    record_hashes: bool = True,
) -> None:
    staging = store.stage(f"job-separation-{version}")
    files: list[Mapping[str, object]] = []

    def entry(name: str, role: str, data: bytes) -> Mapping[str, object]:
        recorded = _entry(name, role, data)
        if record_hashes:
            return recorded
        return {key: value for key, value in recorded.items() if key != "sha256"}

    for role in (*stems, "instrumental"):
        data = f"{version}-{role}-master".encode()
        (staging / f"{role}.wav").write_bytes(data)
        files.append(entry(f"{role}.wav", role, data))
        preview = f"{version}-{role}-preview".encode()
        (staging / f"{role}_preview.mp3").write_bytes(preview)
        files.append(entry(f"{role}_preview.mp3", f"{role}_preview", preview))
    store.commit_separation(
        staging,
        SOURCE_ID,
        {
            "schema_version": 1,
            "kind": "separation",
            "source_id": SOURCE_ID,
            "stems": list(stems),
            "gain_db": gain_db,
            "files": files,
        },
    )


def _commit_render(
    store: ArtifactStore,
    *,
    scope: str,
    key: str,
    roles: Collection[str] = FOUR_STEMS,
    gain_db: float = 0.0,
    source_id: str = SOURCE_ID,
    duration_s: float | None = None,
) -> None:
    staging = store.stage(f"job-render-{key}")
    files: list[Mapping[str, object]] = []
    recorded_roles = list(roles) if scope == "stems" else ["original"]
    for role in recorded_roles:
        data = f"{key}-{role}-master".encode()
        (staging / f"{role}.wav").write_bytes(data)
        files.append(_entry(f"{role}.wav", role, data))
        preview = f"{key}-{role}-preview".encode()
        (staging / f"{role}_preview.mp3").write_bytes(preview)
        files.append(_entry(f"{role}_preview.mp3", f"{role}_preview", preview))
    if scope == "stems":
        data = f"{key}-instrumental-master".encode()
        (staging / "instrumental.wav").write_bytes(data)
        files.append(_entry("instrumental.wav", "instrumental", data))
    manifest: dict[str, object] = {
        "schema_version": 2,
        "kind": "render",
        "render_key": key,
        "source_id": source_id,
        "scope": scope,
        "semitones": 3,
        "speed_percent": 100,
        "gain_db": gain_db,
        "files": files,
    }
    if duration_s is not None:
        manifest["duration_s"] = duration_s
    store.commit_render(staging, key, manifest)


def _service(
    store: ArtifactStore,
    workspace: WorkspaceState,
    media: _MixMedia,
) -> MixPreviewService:
    return MixPreviewService(store, workspace, media, debounce_s=0.01)


def _wait(service: MixPreviewService, timeout: float = 5.0) -> MixPreviewTarget:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        target = service.mix_preview_target(TRACK_ID)
        if target.status != "rendering":
            return target
        time.sleep(0.01)
    raise AssertionError("the mix render did not settle")


def test_neutral_mixer_state_defaults_to_zero_db_unmuted_and_unsoloed() -> None:
    state = MixerState.neutral(FOUR_STEMS)

    assert state.channel("vocals") == MixerChannelState()
    assert state.channel("missing") == MixerChannelState()
    assert state.audible_roles(FOUR_STEMS) == FOUR_STEMS

    changed = state.with_channel("drums", MixerChannelState(gain_db=-6.0, muted=True))
    assert changed.channel("drums").gain_db == -6.0
    assert changed.audible_roles(FOUR_STEMS) == ("vocals", "bass", "other")

    soloed = changed.with_channel("bass", MixerChannelState(gain_db=0.0, muted=False, soloed=True))
    assert soloed.audible_roles(FOUR_STEMS) == ("bass",)


def test_mute_wins_when_a_channel_carries_both_mute_and_solo() -> None:
    state = MixerState.neutral(FOUR_STEMS).with_channel(
        "drums", MixerChannelState(muted=True, soloed=True)
    )

    assert state.audible_roles(FOUR_STEMS) == ("vocals", "bass", "other")

    another_solo = state.with_channel("bass", MixerChannelState(soloed=True))
    assert another_solo.audible_roles(FOUR_STEMS) == ("bass",)


def test_a_mixer_channel_gain_stays_within_the_shared_range() -> None:
    from warblekit.application.views import (
        MAX_MIXER_GAIN_DB,
        MIN_MIXER_GAIN_DB,
        MIXER_GAIN_STEP_DB,
    )

    assert (MIN_MIXER_GAIN_DB, MAX_MIXER_GAIN_DB, MIXER_GAIN_STEP_DB) == (-24.0, 12.0, 0.5)
    assert MixerChannelState(gain_db=MIN_MIXER_GAIN_DB).gain_db == -24.0
    assert MixerChannelState(gain_db=MAX_MIXER_GAIN_DB).gain_db == 12.0


@pytest.mark.parametrize("gain_db", [float("nan"), float("inf"), -24.5, 12.5])
def test_a_mixer_channel_rejects_a_gain_outside_the_shared_range(gain_db: float) -> None:
    with pytest.raises(ValueError, match="gain_db"):
        MixerChannelState(gain_db=gain_db)


def test_each_role_gain_reaches_the_mix_inputs(tmp_path: Path) -> None:
    store, workspace, track = _deps(tmp_path)
    _commit_separation(store, gain_db=-1.5)
    media = _MixMedia()
    service = _service(store, workspace, media)
    state = (
        MixerState.neutral(FOUR_STEMS)
        .with_channel("vocals", MixerChannelState(gain_db=6.0))
        .with_channel("drums", MixerChannelState(gain_db=-6.0))
        .with_channel("bass", MixerChannelState(gain_db=0.5))
    )

    service.request_mix_preview(track, "original", state)
    assert _wait(service).status == "ready"

    ((inputs, _dst, gain_db, _fmt),) = media.calls
    assert {stem.role: stem.gain_db for stem in inputs} == {
        "vocals": 6.0,
        "drums": -6.0,
        "bass": 0.5,
        "other": 0.0,
    }
    assert gain_db == -1.5


def test_reset_produces_neutral_gains_and_clears_mute_and_solo(tmp_path: Path) -> None:
    store, workspace, track = _deps(tmp_path)
    _commit_separation(store)
    media = _MixMedia()
    service = _service(store, workspace, media)
    shaped = (
        MixerState.neutral(FOUR_STEMS)
        .with_channel("vocals", MixerChannelState(gain_db=6.0, muted=True))
        .with_channel("drums", MixerChannelState(gain_db=-3.0, soloed=True))
    )
    reset = shaped.reset(FOUR_STEMS)

    assert all(reset.channel(role) == MixerChannelState() for role in (*FOUR_STEMS, "instrumental"))

    service.request_mix_preview(track, "original", reset)
    assert _wait(service).status == "ready"

    ((inputs, _dst, _gain, _fmt),) = media.calls
    assert all(stem.gain_db == 0 for stem in inputs)
    assert not any(stem.muted or stem.soloed for stem in inputs)


def test_the_original_version_mixes_the_separation_masters_with_its_gain(
    tmp_path: Path,
) -> None:
    store, workspace, track = _deps(tmp_path)
    _commit_separation(store, gain_db=-1.5)
    media = _MixMedia()
    service = _service(store, workspace, media)

    service.request_mix_preview(track, "original", MixerState.neutral(FOUR_STEMS))
    target = _wait(service)

    assert target.status == "ready"
    assert target.error_code is None
    assert target.clip_peak_dbfs == -3.0
    assert target.key.startswith("mix-")
    assert target.url == f"/media/tmp/{Path(target.url).name}"
    assert target.url.startswith("/media/tmp/mix-")

    ((stems, dst, gain_db, fmt),) = media.calls
    separation = store.find_separation(SOURCE_ID)
    assert separation is not None
    masters = tuple(separation.path_for(role) for role in FOUR_STEMS)
    assert all(master is not None for master in masters)
    assert stems == tuple(
        StemMixInput(role=role, master=master)
        for role, master in zip(FOUR_STEMS, masters, strict=True)
        if master is not None
    )
    assert (gain_db, fmt) == (-1.5, MixFormat.FLAC)
    assert dst.parent == store.tmp_dir
    assert all(not str(stem.master).endswith("_preview.mp3") for stem in stems)


def test_a_stems_render_uses_its_own_recorded_masters_and_gain(tmp_path: Path) -> None:
    store, workspace, track = _deps(tmp_path)
    _commit_render(store, scope="stems", key="render-stems", roles=FOUR_STEMS, gain_db=-2.0)
    media = _MixMedia()
    service = _service(store, workspace, media)

    service.request_mix_preview(track, "render-stems", MixerState.neutral(FOUR_STEMS))
    target = _wait(service)

    assert target.status == "ready"
    ((stems, dst, gain_db, _fmt),) = media.calls
    artifact = store.find_render("render-stems")
    assert artifact is not None
    assert [stem.master for stem in stems] == [artifact.path_for(role) for role in FOUR_STEMS]
    assert gain_db == -2.0
    assert dst.parent == store.tmp_dir


@pytest.mark.parametrize(
    ("stems", "expected"),
    [
        (FOUR_STEMS, ("vocals", "drums", "bass", "other")),
        (SIX_STEMS, ("vocals", "drums", "bass", "guitar", "piano", "other")),
    ],
)
def test_every_stem_is_mixed_in_presentation_order_without_the_instrumental(
    tmp_path: Path, stems: tuple[str, ...], expected: tuple[str, ...]
) -> None:
    store, workspace, track = _deps(tmp_path)
    _commit_separation(store, stems=stems)
    media = _MixMedia()
    service = _service(store, workspace, media)

    service.request_mix_preview(track, "original", MixerState.neutral(stems))
    assert _wait(service).status == "ready"

    ((inputs, _dst, _gain, _fmt),) = media.calls
    assert tuple(stem.role for stem in inputs) == expected
    assert "instrumental" not in {stem.role for stem in inputs}
    assert set(expected) <= set(ALL_STEM_ROLES)


def test_rapid_requests_cancel_the_in_flight_render_and_apply_only_the_latest(
    tmp_path: Path,
) -> None:
    store, workspace, track = _deps(tmp_path)
    _commit_separation(store)
    media = _MixMedia()
    service = MixPreviewService(store, workspace, media, debounce_s=0.05)

    service.request_mix_preview(track, "original", MixerState.neutral(FOUR_STEMS))
    first = _wait(service)
    assert first.status == "ready"
    first_path = store.tmp_dir / Path(first.url).name

    media.gate = threading.Event()
    calls_before = len(media.calls)
    loud = MixerState.neutral(FOUR_STEMS).with_channel("vocals", MixerChannelState(gain_db=-6.0))
    service.request_mix_preview(track, "original", loud)
    deadline = time.monotonic() + 5.0
    while len(media.calls) == calls_before and time.monotonic() < deadline:
        time.sleep(0.01)
    assert len(media.calls) > calls_before

    latest = loud.with_channel("drums", MixerChannelState(gain_db=3.0)).with_channel(
        "bass", MixerChannelState(gain_db=-3.0)
    )
    service.request_mix_preview(track, "original", latest)
    pending = service.mix_preview_target(TRACK_ID)
    assert pending.status == "rendering"
    assert pending.key == first.key
    assert pending.url == first.url

    media.gate.set()
    final = _wait(service)

    assert final.status == "ready"
    assert final.key != first.key
    inputs, _dst, _gain, _fmt = media.calls[-1]
    assert {stem.role: stem.gain_db for stem in inputs} == {
        "vocals": -6.0,
        "drums": 3.0,
        "bass": -3.0,
        "other": 0.0,
    }
    assert not first_path.exists()
    final_path = store.tmp_dir / Path(final.url).name
    assert final_path.is_file()
    assert service.mix_preview_available(TRACK_ID, final.key) is True


def test_stop_cancels_deletes_the_temp_file_and_clears_the_target(tmp_path: Path) -> None:
    store, workspace, track = _deps(tmp_path)
    _commit_separation(store)
    media = _MixMedia()
    service = _service(store, workspace, media)

    service.request_mix_preview(track, "original", MixerState.neutral(FOUR_STEMS))
    target = _wait(service)
    path = store.tmp_dir / Path(target.url).name
    assert path.is_file()
    assert service.mix_preview_available(track.track_id, target.key) is True

    service.stop_mix_preview(track.track_id)

    assert not path.exists()
    assert service.mix_preview_target(track.track_id) == MixPreviewTarget()
    assert service.mix_preview_available(track.track_id, target.key) is False


def test_a_missing_master_refuses_to_render_a_partial_mix(tmp_path: Path) -> None:
    store, workspace, track = _deps(tmp_path)
    _commit_separation(store)
    separation = store.find_separation(SOURCE_ID)
    assert separation is not None
    vocals = separation.path_for("vocals")
    assert vocals is not None
    vocals.unlink()
    media = _MixMedia()
    service = _service(store, workspace, media)

    service.request_mix_preview(track, "original", MixerState.neutral(FOUR_STEMS))

    assert service.mix_preview_target(track.track_id).status == "idle"
    assert media.calls == []
    assert list(store.tmp_dir.iterdir()) == []


def test_version_availability_is_false_when_a_stem_master_is_missing(tmp_path: Path) -> None:
    store, workspace, track = _deps(tmp_path)
    _commit_separation(store)
    service = _service(store, workspace, _MixMedia())
    assert service.mix_preview_version_available(track, "original") is True

    separation = store.find_separation(SOURCE_ID)
    assert separation is not None
    vocals = separation.path_for("vocals")
    assert vocals is not None
    vocals.unlink()

    assert service.mix_preview_version_available(track, "original") is False


def test_version_roles_survive_a_missing_master_for_repair(tmp_path: Path) -> None:
    store, workspace, track = _deps(tmp_path)
    _commit_separation(store)
    service = _service(store, workspace, _MixMedia())
    assert service.mix_preview_version_roles(track, "original") == FOUR_STEMS

    separation = store.find_separation(SOURCE_ID)
    assert separation is not None
    vocals = separation.path_for("vocals")
    assert vocals is not None
    vocals.unlink()

    assert service.mix_preview_version_roles(track, "original") == FOUR_STEMS


def test_a_stems_render_missing_a_master_is_unavailable_but_keeps_its_roles(
    tmp_path: Path,
) -> None:
    store, workspace, track = _deps(tmp_path)
    _commit_render(store, scope="stems", key="render-stems")
    service = _service(store, workspace, _MixMedia())
    assert service.mix_preview_version_available(track, "render-stems") is True
    assert service.mix_preview_version_roles(track, "render-stems") == FOUR_STEMS

    artifact = store.find_render("render-stems")
    assert artifact is not None
    vocals = artifact.path_for("vocals")
    assert vocals is not None
    vocals.unlink()

    assert service.mix_preview_version_available(track, "render-stems") is False
    assert service.mix_preview_version_roles(track, "render-stems") == FOUR_STEMS


@pytest.mark.parametrize("version_key", ["original", "render-master"])
def test_a_version_without_stems_has_no_target(tmp_path: Path, version_key: str) -> None:
    store, workspace, track = _deps(tmp_path)
    if version_key != "original":
        _commit_render(store, scope="original", key=version_key)
    media = _MixMedia()
    service = _service(store, workspace, media)

    service.request_mix_preview(track, version_key, MixerState())

    assert service.mix_preview_target(track.track_id) == MixPreviewTarget()
    assert media.calls == []


def test_a_free_space_failure_keeps_the_previous_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, workspace, track = _deps(tmp_path)
    _commit_separation(store)
    media = _MixMedia()
    service = _service(store, workspace, media)

    service.request_mix_preview(track, "original", MixerState.neutral(FOUR_STEMS))
    previous = _wait(service)
    assert previous.status == "ready"

    def full(*_args: object, **_kwargs: object) -> None:
        raise WarblekitError(errors.STORAGE_DISK_FULL, "not enough room")

    monkeypatch.setattr("warblekit.application.collaborators.mix.require_free_space", full)
    louder = MixerState.neutral(FOUR_STEMS).with_channel("vocals", MixerChannelState(gain_db=6.0))
    service.request_mix_preview(track, "original", louder)
    target = _wait(service)

    assert target.status == "failed"
    assert target.error_code == errors.STORAGE_DISK_FULL
    assert target.key == previous.key
    assert target.url == previous.url
    assert target.clip_peak_dbfs == previous.clip_peak_dbfs
    assert service.mix_preview_available(track.track_id, previous.key) is True


def test_a_failed_render_for_a_new_version_drops_the_previous_versions_mix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, workspace, track = _deps(tmp_path)
    _commit_separation(store)
    _commit_render(store, scope="stems", key="render-stems")
    media = _MixMedia()
    service = _service(store, workspace, media)

    service.request_mix_preview(track, "original", MixerState.neutral(FOUR_STEMS))
    previous = _wait(service)
    assert previous.status == "ready"
    previous_path = store.tmp_dir / Path(previous.url).name
    assert previous_path.is_file()

    def fail(*_args: object, **_kwargs: object) -> MixResult:
        raise WarblekitError(errors.MEDIA_ENCODE_FAILED, "fake mix failure")

    monkeypatch.setattr(media, "mix_stems", fail)
    service.request_mix_preview(track, "render-stems", MixerState.neutral(FOUR_STEMS))
    target = _wait(service)

    assert target.status == "failed"
    assert target.error_code == errors.MEDIA_ENCODE_FAILED
    assert target.key == ""
    assert target.url == ""
    assert not previous_path.exists()
    assert service.mix_preview_available(TRACK_ID, previous.key) is False


def test_the_measured_peak_matches_only_its_balance_and_input_set(tmp_path: Path) -> None:
    store, workspace, track = _deps(tmp_path)
    _commit_separation(store)
    _commit_render(store, scope="stems", key="render-stems")
    media = _MixMedia(peak_dbfs=3.0)
    service = _service(store, workspace, media)
    neutral = MixerState.neutral(FOUR_STEMS)

    service.request_mix_preview(track, "original", neutral)
    assert _wait(service).status == "ready"
    assert service.mix_preview_clip_peak(track, "original", neutral) == 3.0

    boosted = neutral.with_channel("vocals", MixerChannelState(gain_db=6.0))
    assert service.mix_preview_clip_peak(track, "original", boosted) is None

    muted = neutral.with_channel("drums", MixerChannelState(muted=True))
    assert service.mix_preview_clip_peak(track, "original", muted) is None

    soloed = neutral.with_channel("bass", MixerChannelState(soloed=True))
    assert service.mix_preview_clip_peak(track, "original", soloed) is None


def test_a_new_render_set_does_not_inherit_the_previous_versions_peak(
    tmp_path: Path,
) -> None:
    store, workspace, track = _deps(tmp_path)
    _commit_render(store, scope="stems", key="render-one")
    service = _service(store, workspace, _MixMedia(peak_dbfs=2.5))
    neutral = MixerState.neutral(FOUR_STEMS)

    service.request_mix_preview(track, "render-one", neutral)
    assert _wait(service).status == "ready"
    assert service.mix_preview_clip_peak(track, "render-one", neutral) == 2.5

    _commit_render(store, scope="stems", key="render-two")

    assert service.mix_preview_clip_peak(track, "render-two", neutral) is None


def test_a_new_input_set_invalidates_the_measured_peak(tmp_path: Path) -> None:
    store, workspace, track = _deps(tmp_path)
    _commit_separation(store, version="v1")
    service = _service(store, workspace, _MixMedia(peak_dbfs=2.0))
    neutral = MixerState.neutral(FOUR_STEMS)

    service.request_mix_preview(track, "original", neutral)
    assert _wait(service).status == "ready"
    assert service.mix_preview_clip_peak(track, "original", neutral) == 2.0

    _commit_separation(store, version="v2")

    assert service.mix_preview_clip_peak(track, "original", neutral) is None


def test_a_pending_replacement_withholds_the_measured_peak_from_the_new_balance(
    tmp_path: Path,
) -> None:
    store, workspace, track = _deps(tmp_path)
    _commit_separation(store)
    media = _MixMedia(peak_dbfs=3.0)
    service = _service(store, workspace, media)
    neutral = MixerState.neutral(FOUR_STEMS)

    service.request_mix_preview(track, "original", neutral)
    assert _wait(service).status == "ready"
    assert service.mix_preview_clip_peak(track, "original", neutral) == 3.0

    media.peak_dbfs = -9.0
    gate = threading.Event()
    media.gate = gate
    quieter = neutral.with_channel("vocals", MixerChannelState(gain_db=-6.0))
    service.request_mix_preview(track, "original", quieter)
    try:
        assert service.mix_preview_target(TRACK_ID).status == "rendering"
        assert service.mix_preview_clip_peak(track, "original", quieter) is None
    finally:
        gate.set()

    assert _wait(service).status == "ready"
    assert service.mix_preview_clip_peak(track, "original", quieter) == -9.0


def test_a_failed_replacement_reports_the_peak_only_for_the_balance_that_measured_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, workspace, track = _deps(tmp_path)
    _commit_separation(store)
    media = _MixMedia(peak_dbfs=3.0)
    service = _service(store, workspace, media)
    neutral = MixerState.neutral(FOUR_STEMS)

    service.request_mix_preview(track, "original", neutral)
    assert _wait(service).status == "ready"

    def fail(*_args: object, **_kwargs: object) -> MixResult:
        raise WarblekitError(errors.MEDIA_ENCODE_FAILED, "fake mix failure")

    monkeypatch.setattr(media, "mix_stems", fail)
    quieter = neutral.with_channel("vocals", MixerChannelState(gain_db=-6.0))
    service.request_mix_preview(track, "original", quieter)
    target = _wait(service)

    assert target.status == "failed"
    assert service.mix_preview_clip_peak(track, "original", quieter) is None
    assert service.mix_preview_clip_peak(track, "original", neutral) == 3.0
