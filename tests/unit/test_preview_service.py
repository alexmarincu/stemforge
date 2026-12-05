"""The playback poll resolves one preview target instead of every Output row."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from tests.unit.artifact_fixtures import commit_source as _commit_source
from tests.unit.artifact_fixtures import file_entry as _entry

from stemforge.application.collaborators.preview import PreviewService
from stemforge.application.identity import separation_key
from stemforge.application.state import WorkspaceState
from stemforge.artifacts import ArtifactStore
from stemforge.domain.models import OriginKind, Source, SourceMetadata, Track
from stemforge.domain.waveform import (
    WAVEFORM_BUCKET_COUNT,
    Waveform,
    waveform_document,
    waveform_role,
    waveform_sidecar_name,
)
from stemforge.platform.paths import AppPaths

pytestmark = pytest.mark.unit

SOURCE_ID = "source-preview-availability"
TRACK_ID = "track-preview-availability"
RENDER_KEY = "render-original-p3"


def _service(tmp_path: Path) -> tuple[PreviewService, Track, ArtifactStore]:
    paths = AppPaths.for_home(tmp_path / "home").ensure()
    store = ArtifactStore(paths)
    artifact = _commit_source(store, SOURCE_ID)
    preview = artifact.path_for("preview")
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
    return PreviewService(store, workspace), track, store


def test_the_original_preview_is_available_until_its_file_disappears(tmp_path: Path) -> None:
    service, track, _store = _service(tmp_path)
    assert service.preview_available(track.track_id, "original") is True

    path = track.source.preview_path
    assert path is not None
    path.unlink()

    assert service.preview_available(track.track_id, "original") is False
    assert service.preview_available("missing-track", "original") is False


def _original_waveform_path(store: ArtifactStore) -> Path:
    artifact = store.find_source(SOURCE_ID)
    assert artifact is not None
    path = artifact.path_for("original_waveform")
    assert path is not None
    return path


def _rewrite_same_size(path: Path, payload: bytes) -> None:
    size = path.stat().st_size
    assert len(payload) <= size
    path.write_bytes(payload + b" " * (size - len(payload)))


def test_the_original_waveform_resolves_for_the_original_key(tmp_path: Path) -> None:
    service, track, _store = _service(tmp_path)

    waveform = service.waveform(track, "original")

    assert waveform is not None
    assert waveform.duration_s == 180.0
    assert len(waveform.peaks) == WAVEFORM_BUCKET_COUNT
    assert set(waveform.peaks) == {0.25}


def test_the_waveform_ignores_unknown_tracks_and_unimplemented_keys(tmp_path: Path) -> None:
    service, track, _store = _service(tmp_path)

    assert service.waveform(track, "master") is None
    assert service.waveform(track, "render:not-a-set:original") is None
    assert service.waveform(track, "sep-key:vocals") is None
    missing = replace(
        track, track_id="missing-track", source=replace(track.source, source_id="missing")
    )
    assert service.waveform(missing, "original") is None


def test_a_missing_waveform_returns_none(tmp_path: Path) -> None:
    service, track, store = _service(tmp_path)
    _original_waveform_path(store).unlink()

    assert service.waveform(track, "original") is None


def test_a_malformed_waveform_returns_none_instead_of_raising(tmp_path: Path) -> None:
    service, track, store = _service(tmp_path)
    path = _original_waveform_path(store)
    _rewrite_same_size(path, b"{not json")

    assert service.waveform(track, "original") is None


def test_a_wrong_schema_version_returns_none(tmp_path: Path) -> None:
    service, track, store = _service(tmp_path)
    path = _original_waveform_path(store)
    _rewrite_same_size(
        path, path.read_bytes().replace(b'"schema_version": 1', b'"schema_version": 2')
    )

    assert service.waveform(track, "original") is None


def test_a_wrong_bucket_count_returns_none(tmp_path: Path) -> None:
    service, track, store = _service(tmp_path)
    path = _original_waveform_path(store)
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["peaks"].pop()
    _rewrite_same_size(path, json.dumps(payload, separators=(",", ":")).encode())

    assert service.waveform(track, "original") is None


def test_a_negative_peak_returns_none(tmp_path: Path) -> None:
    service, track, store = _service(tmp_path)
    path = _original_waveform_path(store)
    _rewrite_same_size(path, path.read_bytes().replace(b"0.25", b"-0.2", 1))

    assert service.waveform(track, "original") is None


def _waveform_bytes(peak: float = 0.5, duration_s: float = 180.0) -> bytes:
    return json.dumps(
        waveform_document(Waveform(duration_s=duration_s, peaks=(peak,) * WAVEFORM_BUCKET_COUNT))
    ).encode()


def _commit_master_render(
    store: ArtifactStore,
    *,
    render_key: str = RENDER_KEY,
    waveform: bytes | None = None,
) -> None:
    staging = store.stage(f"job-render-{render_key}")
    preview = b"render-preview"
    (staging / "original_preview.mp3").write_bytes(preview)
    sidecar = waveform if waveform is not None else _waveform_bytes()
    (staging / "original_waveform.json").write_bytes(sidecar)
    store.commit_render(
        staging,
        render_key,
        {
            "schema_version": 2,
            "kind": "render",
            "render_key": render_key,
            "source_id": SOURCE_ID,
            "scope": "original",
            "semitones": 3,
            "created_at": datetime.now(UTC).isoformat(),
            "files": [
                _entry("original_preview.mp3", "original_preview", preview),
                _entry("original_waveform.json", waveform_role("original"), sidecar),
            ],
        },
    )


def test_a_master_render_waveform_resolves_for_its_bare_and_member_keys(
    tmp_path: Path,
) -> None:
    service, track, store = _service(tmp_path)
    _commit_master_render(store)

    bare = service.waveform(track, RENDER_KEY)
    member = service.waveform(track, f"render:{RENDER_KEY}:original")

    assert bare is not None
    assert member is not None
    assert bare.duration_s == 180.0
    assert set(bare.peaks) == {0.5}
    assert member == bare
    assert service.waveform(track, f"render:{RENDER_KEY}:drums") is None


def _commit_stems_render(
    store: ArtifactStore,
    *,
    render_key: str = "render-stems-p3",
    stems: tuple[str, ...] = ("vocals", "drums", "bass", "other"),
) -> None:
    staging = store.stage(f"job-render-{render_key}")
    files = []
    peaks = {role: 0.1 * (index + 1) for index, role in enumerate((*stems, "instrumental"))}
    for role, peak in peaks.items():
        preview = f"{role}-preview".encode()
        (staging / f"{role}_preview.mp3").write_bytes(preview)
        files.append(_entry(f"{role}_preview.mp3", f"{role}_preview", preview))
        sidecar = _waveform_bytes(peak=peak)
        (staging / f"{role}_waveform.json").write_bytes(sidecar)
        files.append(_entry(f"{role}_waveform.json", waveform_role(role), sidecar))
    store.commit_render(
        staging,
        render_key,
        {
            "schema_version": 2,
            "kind": "render",
            "render_key": render_key,
            "source_id": SOURCE_ID,
            "scope": "stems",
            "semitones": 3,
            "created_at": datetime.now(UTC).isoformat(),
            "files": files,
            "inputs": [
                {"role": role, "artifact": f"stems/{role}.wav", "sha256": "0" * 64}
                for role in stems
            ],
        },
    )


def test_a_stems_render_waveform_follows_each_members_own_sidecar(tmp_path: Path) -> None:
    service, track, store = _service(tmp_path)
    _commit_stems_render(store)

    bare = service.waveform(track, "render-stems-p3")
    vocals = service.waveform(track, "render:render-stems-p3:vocals")
    instrumental = service.waveform(track, "render:render-stems-p3:instrumental")
    drums = service.waveform(track, "render:render-stems-p3:drums")

    assert bare is not None
    assert vocals is not None
    assert instrumental is not None
    assert drums is not None
    assert set(bare.peaks) == {0.5}
    assert set(vocals.peaks) == {0.1}
    assert set(instrumental.peaks) == {0.5}
    assert set(drums.peaks) == {0.2}
    assert service.waveform(track, "render:render-stems-p3:original") is None
    assert service.waveform(track, "render:render-stems-p3:banjo") is None


def _render_waveform_path(store: ArtifactStore, render_key: str, role: str) -> Path:
    artifact = store.find_render(render_key)
    assert artifact is not None
    path = artifact.path_for(waveform_role(role))
    assert path is not None
    return path


def _blank_sidecar(path: Path) -> None:
    _rewrite_same_size(path, b" ")


def _future_schema(path: Path) -> None:
    _rewrite_same_size(
        path, path.read_bytes().replace(b'"schema_version": 1', b'"schema_version": 2')
    )


def _short_bucket_list(path: Path) -> None:
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["peaks"].pop()
    _rewrite_same_size(path, json.dumps(payload, separators=(",", ":")).encode())


def _non_finite_peak(path: Path) -> None:
    _rewrite_same_size(path, path.read_bytes().replace(b"0.5", b"NaN", 1))


def _negative_peak(path: Path) -> None:
    _rewrite_same_size(path, path.read_bytes().replace(b"0.5", b"-1", 1))


@pytest.mark.parametrize(
    "corrupt",
    [_blank_sidecar, _future_schema, _short_bucket_list, _non_finite_peak, _negative_peak],
    ids=["invalid-json", "wrong-schema", "wrong-count", "non-finite", "negative"],
)
def test_a_malformed_render_waveform_returns_none(
    tmp_path: Path, corrupt: Callable[[Path], None]
) -> None:
    service, track, store = _service(tmp_path)
    _commit_master_render(store)
    corrupt(_render_waveform_path(store, RENDER_KEY, "original"))

    assert service.waveform(track, RENDER_KEY) is None


def test_a_missing_render_waveform_returns_none(tmp_path: Path) -> None:
    service, track, store = _service(tmp_path)
    _commit_master_render(store)
    _render_waveform_path(store, RENDER_KEY, "original").unlink()

    assert service.waveform(track, RENDER_KEY) is None


def test_a_malformed_sibling_sidecar_only_affects_that_members_strip(tmp_path: Path) -> None:
    service, track, store = _service(tmp_path)
    _commit_stems_render(store)
    _blank_sidecar(_render_waveform_path(store, "render-stems-p3", "vocals"))

    assert service.waveform(track, "render:render-stems-p3:vocals") is None
    assert service.waveform(track, "render:render-stems-p3:drums") is not None
    assert service.waveform(track, "render-stems-p3") is not None


def test_an_invalid_render_pair_never_answers_a_waveform(tmp_path: Path) -> None:
    service, track, store = _service(tmp_path)
    staging = store.stage("job-render-invalid-pair")
    preview = b"render-preview"
    sidecar = _waveform_bytes()
    (staging / "original_preview.mp3").write_bytes(preview)
    (staging / "original_waveform.json").write_bytes(sidecar)
    store.commit_render(
        staging,
        "render-invalid-pair",
        {
            "schema_version": 2,
            "kind": "render",
            "render_key": "render-invalid-pair",
            "source_id": SOURCE_ID,
            "scope": "original",
            "semitones": 0,
            "created_at": datetime.now(UTC).isoformat(),
            "files": [
                _entry("original_preview.mp3", "original_preview", preview),
                _entry("original_waveform.json", waveform_role("original"), sidecar),
            ],
        },
    )

    assert service.waveform(track, "render-invalid-pair") is None
    assert service.waveform(track, "render:render-invalid-pair:original") is None


def test_a_master_render_answers_its_primary_and_member_keys(tmp_path: Path) -> None:
    service, track, store = _service(tmp_path)
    staging = store.stage("job-render")
    preview = b"render-preview"
    (staging / "original_preview.mp3").write_bytes(preview)
    artifact = store.commit_render(
        staging,
        RENDER_KEY,
        {
            "schema_version": 1,
            "kind": "render",
            "render_key": RENDER_KEY,
            "source_id": SOURCE_ID,
            "scope": "original",
            "semitones": 3,
            "created_at": datetime.now(UTC).isoformat(),
            "files": [_entry("original_preview.mp3", "original_preview", preview)],
        },
    )

    assert service.preview_available(track.track_id, RENDER_KEY) is True
    assert service.preview_available(track.track_id, f"render:{RENDER_KEY}:original") is True
    assert service.preview_available(track.track_id, f"render:{RENDER_KEY}:drums") is False

    path = artifact.path_for("original_preview")
    assert path is not None
    path.unlink()

    assert service.preview_available(track.track_id, RENDER_KEY) is False
    assert service.preview_available(track.track_id, f"render:{RENDER_KEY}:original") is False


def test_a_stems_render_answers_only_its_recorded_members(tmp_path: Path) -> None:
    service, track, store = _service(tmp_path)
    staging = store.stage("job-render-stems")
    instrumental = b"instrumental-preview"
    vocals = b"vocals-preview"
    (staging / "instrumental_preview.mp3").write_bytes(instrumental)
    (staging / "vocals_preview.mp3").write_bytes(vocals)
    store.commit_render(
        staging,
        "render-stems-p3",
        {
            "schema_version": 1,
            "kind": "render",
            "render_key": "render-stems-p3",
            "source_id": SOURCE_ID,
            "scope": "stems",
            "semitones": 3,
            "created_at": datetime.now(UTC).isoformat(),
            "files": [
                _entry("instrumental_preview.mp3", "instrumental_preview", instrumental),
                _entry("vocals_preview.mp3", "vocals_preview", vocals),
            ],
        },
    )

    assert service.preview_available(track.track_id, "render-stems-p3") is True
    assert service.preview_available(track.track_id, "render:render-stems-p3:vocals") is True
    assert service.preview_available(track.track_id, "render:render-stems-p3:original") is False
    assert service.preview_available(track.track_id, "render:render-stems-p3:drums") is False


def test_a_render_without_a_valid_semitone_is_not_offered(tmp_path: Path) -> None:
    """Availability agrees with render_views, which drops an invalid semitone."""
    service, track, store = _service(tmp_path)
    staging = store.stage("job-invalid-render")
    preview = b"render-preview"
    (staging / "original_preview.mp3").write_bytes(preview)
    store.commit_render(
        staging,
        "render-original-invalid",
        {
            "schema_version": 1,
            "kind": "render",
            "render_key": "render-original-invalid",
            "source_id": SOURCE_ID,
            "scope": "original",
            "semitones": 0,
            "created_at": datetime.now(UTC).isoformat(),
            "files": [_entry("original_preview.mp3", "original_preview", preview)],
        },
    )

    assert service.preview_available(track.track_id, "render-original-invalid") is False
    assert (
        service.preview_available(track.track_id, "render:render-original-invalid:original")
        is False
    )


def test_a_separation_member_answers_only_its_current_set(tmp_path: Path) -> None:
    service, track, store = _service(tmp_path)
    staging = store.stage("job-stems")
    vocals = b"vocals-preview"
    (staging / "vocals_preview.mp3").write_bytes(vocals)
    artifact = store.commit_separation(
        staging,
        SOURCE_ID,
        {
            "schema_version": 1,
            "kind": "separation",
            "source_id": SOURCE_ID,
            "files": [_entry("vocals_preview.mp3", "vocals_preview", vocals)],
        },
    )
    set_key = separation_key(artifact)

    assert service.preview_available(track.track_id, f"{set_key}:vocals") is True
    assert service.preview_available(track.track_id, f"{set_key}:drums") is False
    assert service.preview_available(track.track_id, "sep-other:vocals") is False
    assert service.preview_available(track.track_id, "not-a-known-key") is False


def test_a_six_stem_separation_member_answers_guitar_and_piano(tmp_path: Path) -> None:
    service, track, store = _service(tmp_path)
    staging = store.stage("job-stems-six")
    files = []
    for role in ("guitar", "piano"):
        data = f"{role}-preview".encode()
        (staging / f"{role}_preview.mp3").write_bytes(data)
        files.append(_entry(f"{role}_preview.mp3", f"{role}_preview", data))
    artifact = store.commit_separation(
        staging,
        SOURCE_ID,
        {
            "schema_version": 1,
            "kind": "separation",
            "source_id": SOURCE_ID,
            "stems": ["vocals", "drums", "bass", "other", "guitar", "piano"],
            "files": files,
        },
    )
    set_key = separation_key(artifact)

    assert service.preview_available(track.track_id, f"{set_key}:guitar") is True
    assert service.preview_available(track.track_id, f"{set_key}:piano") is True
    assert service.preview_available(track.track_id, f"{set_key}:drums") is False
    assert service.preview_available(track.track_id, f"{set_key}:banjo") is False


SEPARATION_AMPLITUDES = {
    "vocals": 0.1,
    "drums": 0.3,
    "bass": 0.5,
    "other": 0.7,
    "instrumental": 0.9,
}
SEPARATION_STEMS = ("vocals", "drums", "bass", "other")


def _separation_waveform(
    *,
    duration_s: float = 180.0,
    peaks: tuple[float, ...] = (0.4,) * WAVEFORM_BUCKET_COUNT,
) -> bytes:
    return json.dumps(waveform_document(Waveform(duration_s=duration_s, peaks=peaks))).encode()


def _commit_separation_with_waveforms(
    store: ArtifactStore,
    amplitudes: dict[str, float] | None = None,
) -> str:
    staging = store.stage("job-separation-waveform")
    files = []
    for role in (*SEPARATION_STEMS, "instrumental"):
        master = f"{role}-master".encode()
        (staging / f"{role}.wav").write_bytes(master)
        files.append(_entry(f"{role}.wav", role, master))
    for role, amplitude in (
        amplitudes if amplitudes is not None else SEPARATION_AMPLITUDES
    ).items():
        payload = _separation_waveform(peaks=(amplitude,) * WAVEFORM_BUCKET_COUNT)
        (staging / waveform_sidecar_name(role)).write_bytes(payload)
        files.append(_entry(waveform_sidecar_name(role), waveform_role(role), payload))
    artifact = store.commit_separation(
        staging,
        SOURCE_ID,
        {
            "schema_version": 1,
            "kind": "separation",
            "source_id": SOURCE_ID,
            "stems": list(SEPARATION_STEMS),
            "files": files,
        },
    )
    return separation_key(artifact)


def _separation_waveform_path(store: ArtifactStore, role: str) -> Path:
    artifact = store.find_separation(SOURCE_ID)
    assert artifact is not None
    path = artifact.path_for(waveform_role(role))
    assert path is not None
    return path


def test_a_separation_member_resolves_its_own_waveform(tmp_path: Path) -> None:
    service, track, store = _service(tmp_path)
    set_key = _commit_separation_with_waveforms(store)

    for role, amplitude in SEPARATION_AMPLITUDES.items():
        waveform = service.waveform(track, f"{set_key}:{role}")
        assert waveform is not None, role
        assert waveform.duration_s == 180.0
        assert set(waveform.peaks) == {amplitude}, role

    assert service.waveform(track, f"{set_key}:banjo") is None
    assert service.waveform(track, "other-set:vocals") is None


def test_a_separation_without_a_listed_waveform_stays_playable(tmp_path: Path) -> None:
    """A set committed before the sidecar contract still plays every row."""
    service, track, store = _service(tmp_path)
    set_key = _commit_separation_with_waveforms(store, amplitudes={})

    for role in (*SEPARATION_STEMS, "instrumental"):
        assert service.waveform(track, f"{set_key}:{role}") is None, role
    assert store.find_separation(SOURCE_ID) is not None
    artifact = store.find_separation(SOURCE_ID)
    assert artifact is not None
    assert artifact.path_for("vocals") is not None


def test_a_missing_separation_waveform_only_affects_its_own_role(tmp_path: Path) -> None:
    service, track, store = _service(tmp_path)
    set_key = _commit_separation_with_waveforms(store, amplitudes={"vocals": 0.1})

    assert service.waveform(track, f"{set_key}:vocals") is not None
    assert service.waveform(track, f"{set_key}:drums") is None
    assert store.find_separation(SOURCE_ID) is not None


def test_a_malformed_separation_waveform_only_affects_its_own_role(tmp_path: Path) -> None:
    service, track, store = _service(tmp_path)
    set_key = _commit_separation_with_waveforms(store)
    path = _separation_waveform_path(store, "drums")
    _rewrite_same_size(path, b"{not json")

    assert service.waveform(track, f"{set_key}:drums") is None
    assert service.waveform(track, f"{set_key}:vocals") is not None
    assert store.find_separation(SOURCE_ID) is not None


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(lambda payload: {**payload, "schema_version": 2}, id="schema"),
        pytest.param(lambda payload: {**payload, "buckets": 999}, id="buckets"),
        pytest.param(
            lambda payload: {**payload, "peaks": payload["peaks"][:-1]},
            id="count",
        ),
        pytest.param(
            lambda payload: {**payload, "peaks": [float("inf"), *payload["peaks"][1:]]},
            id="non-finite",
        ),
        pytest.param(
            lambda payload: {**payload, "peaks": [-0.1, *payload["peaks"][1:]]},
            id="negative",
        ),
    ],
)
def test_an_invalid_separation_envelope_is_a_placeholder(
    tmp_path: Path, mutate: Callable[[dict[str, object]], dict[str, object]]
) -> None:
    service, track, store = _service(tmp_path)
    set_key = _commit_separation_with_waveforms(store)
    path = _separation_waveform_path(store, "drums")
    payload = json.loads(path.read_text(encoding="utf-8"))
    mutated = json.dumps(mutate(payload), separators=(",", ":")).encode()
    _rewrite_same_size(path, mutated)

    assert service.waveform(track, f"{set_key}:drums") is None
    assert service.waveform(track, f"{set_key}:vocals") is not None
    assert store.find_separation(SOURCE_ID) is not None


def test_a_six_stem_render_member_answers_guitar_and_piano(tmp_path: Path) -> None:
    service, track, store = _service(tmp_path)
    staging = store.stage("job-render-six")
    guitar = b"guitar-preview"
    (staging / "guitar_preview.mp3").write_bytes(guitar)
    render_key = "render-stems-six"
    store.commit_render(
        staging,
        render_key,
        {
            "schema_version": 1,
            "kind": "render",
            "render_key": render_key,
            "source_id": SOURCE_ID,
            "scope": "stems",
            "semitones": 3,
            "created_at": datetime.now(UTC).isoformat(),
            "inputs": [
                {
                    "role": role,
                    "artifact": f"stems/{role}.wav",
                    "sha256": "0" * 64,
                }
                for role in ("vocals", "drums", "bass", "other", "guitar", "piano")
            ],
            "files": [_entry("guitar_preview.mp3", "guitar_preview", guitar)],
        },
    )

    assert service.preview_available(track.track_id, f"render:{render_key}:guitar") is True
    assert service.preview_available(track.track_id, f"render:{render_key}:piano") is False
    assert service.preview_available(track.track_id, f"render:{render_key}:banjo") is False
