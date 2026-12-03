"""The application read behind the Outputs card: versions, rows, and fallback."""

from __future__ import annotations

import hashlib
from collections.abc import Collection, Mapping
from datetime import UTC, datetime
from pathlib import Path

import pytest
from tests.unit.artifact_fixtures import commit_source as _commit_source
from tests.unit.artifact_fixtures import file_entry as _file_entry

from stemforge.application import WorkspaceService
from stemforge.application.identity import separation_key
from stemforge.artifacts import ArtifactStore
from stemforge.domain.display import (
    ORIGINAL_LABEL_KEY,
    RENDER_LABEL_KEY,
    RENDER_SHIFT_SPEED_LABEL_KEY,
    RENDER_SPEED_LABEL_KEY,
    SHIFTED_MASTER_LABEL_KEY,
    LabelRef,
    role_label_key,
)
from stemforge.domain.models import OriginKind, RenderScope, Source, SourceMetadata, Track
from stemforge.domain.workspace import Workspace
from stemforge.platform.paths import AppPaths
from stemforge.settings import SettingsStore

pytestmark = pytest.mark.unit

SOURCE_ID = "source-outputs"
TRACK_ID = "track-outputs"


def _service(tmp_path: Path) -> tuple[WorkspaceService, ArtifactStore, Track]:
    paths = AppPaths.for_home(tmp_path / "home").ensure()
    settings = SettingsStore(paths)
    store = ArtifactStore(paths)
    source = _commit_source(store, SOURCE_ID)
    preview = source.path_for("preview")
    assert preview is not None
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
    workspace = Workspace()
    workspace.add_track(track)
    service = WorkspaceService(
        settings,
        paths=paths,
        artifacts=store,
        workspace=workspace,
    )
    return service, store, track


def _commit_separation(
    store: ArtifactStore,
    *,
    version: str = "v1",
    stems: Collection[str] = ("vocals", "drums", "bass", "other"),
    preview_roles: Collection[str] | None = None,
) -> tuple[str, dict[str, str]]:
    """Commit the Separation outputs; return the set key and stem hashes."""
    previews = set(preview_roles) if preview_roles is not None else {*stems, "instrumental"}
    staging = store.stage(f"job-separation-{version}")
    hashes: dict[str, str] = {}
    files: list[Mapping[str, object]] = []
    for role in stems:
        data = f"{version}-{role}-audio".encode()
        (staging / f"{role}.wav").write_bytes(data)
        hashes[role] = hashlib.sha256(data).hexdigest()
        files.append(_file_entry(f"{role}.wav", role, data))
        if role in previews:
            preview = f"{version}-{role}-preview".encode()
            (staging / f"{role}_preview.mp3").write_bytes(preview)
            files.append(_file_entry(f"{role}_preview.mp3", f"{role}_preview", preview))
    instrumental = f"{version}-instrumental-audio".encode()
    (staging / "instrumental.wav").write_bytes(instrumental)
    files.append(_file_entry("instrumental.wav", "instrumental", instrumental))
    if "instrumental" in previews:
        instrumental_preview = f"{version}-instrumental-preview".encode()
        (staging / "instrumental_preview.mp3").write_bytes(instrumental_preview)
        files.append(
            _file_entry(
                "instrumental_preview.mp3",
                "instrumental_preview",
                instrumental_preview,
            )
        )
    artifact = store.commit_separation(
        staging,
        SOURCE_ID,
        {
            "schema_version": 1,
            "kind": "separation",
            "source_id": SOURCE_ID,
            "stems": list(stems),
            "files": files,
        },
    )
    return separation_key(artifact), hashes


def _commit_render(
    store: ArtifactStore,
    *,
    scope: str,
    semitones: int,
    speed_percent: int = 100,
    duration_s: float | None = None,
    schema_version: int = 2,
    created_at: datetime | None = None,
    inputs: Mapping[str, str] | None = None,
    tag: str | None = None,
    roles: Collection[str] = (
        "vocals",
        "instrumental",
        "drums",
        "bass",
        "other",
    ),
    preview_roles: Collection[str] = (
        "original",
        "vocals",
        "instrumental",
        "drums",
        "bass",
        "other",
    ),
) -> str:
    key = f"render-{scope}-{semitones:+d}".replace("+", "p").replace("-", "m")
    if speed_percent != 100:
        key += f"-s{speed_percent}"
    if tag is not None:
        key += f"-{tag}"
    staging = store.stage(f"job-render-{key}")
    files: list[Mapping[str, object]] = []
    if scope == "original":
        data = f"render-master-{semitones}-{tag}".encode()
        (staging / "original.wav").write_bytes(data)
        files.append(_file_entry("original.wav", "original", data))
        if "original" in preview_roles:
            preview = f"render-master-preview-{semitones}-{tag}".encode()
            (staging / "original_preview.mp3").write_bytes(preview)
            files.append(_file_entry("original_preview.mp3", "original_preview", preview))
    else:
        for role in roles:
            data = f"render-stems-{semitones}-{role}-{tag}".encode()
            (staging / f"{role}.wav").write_bytes(data)
            files.append(_file_entry(f"{role}.wav", role, data))
            if role in preview_roles:
                preview = f"render-stems-preview-{semitones}-{role}-{tag}".encode()
                (staging / f"{role}_preview.mp3").write_bytes(preview)
                files.append(_file_entry(f"{role}_preview.mp3", f"{role}_preview", preview))
    manifest: dict[str, object] = {
        "schema_version": schema_version,
        "kind": "render",
        "render_key": key,
        "source_id": SOURCE_ID,
        "scope": scope,
        "semitones": semitones,
        "speed_percent": speed_percent,
        "gain_db": 0.0,
        "files": files,
    }
    if duration_s is not None:
        manifest["duration_s"] = duration_s
    if created_at is not None:
        manifest["created_at"] = created_at.isoformat()
    if inputs is not None:
        manifest["inputs"] = [
            {"role": role, "artifact": f"stems/{role}.wav", "sha256": digest}
            for role, digest in inputs.items()
        ]
    store.commit_render(staging, key, manifest)
    return key


def test_a_track_without_a_separation_has_only_the_original_version(tmp_path: Path) -> None:
    service, _store, track = _service(tmp_path)

    view = service.track_outputs(track, "original")

    assert [version.key for version in view.versions] == ["original"]
    assert view.active is view.versions[0]
    assert view.fell_back is False
    assert view.has_separation is False
    assert [row.key for row in view.active.outputs] == ["original"]
    row = view.active.outputs[0]
    assert row.role == "original"
    assert row.label == LabelRef(key=ORIGINAL_LABEL_KEY)
    assert row.preview is not None
    assert row.preview.key == "original"
    assert row.export_key == "master"
    assert row.primary is False


def test_a_separation_adds_five_rows_in_card_order(tmp_path: Path) -> None:
    service, store, track = _service(tmp_path)
    set_key, _hashes = _commit_separation(store)

    view = service.track_outputs(track, "original")

    assert view.has_separation is True
    assert [version.key for version in view.versions] == ["original"]
    rows = view.active.outputs
    assert [row.key for row in rows] == [
        "original",
        "vocals",
        "instrumental",
        "drums",
        "bass",
        "other",
    ]
    assert [row.role for row in rows] == [row.key for row in rows]
    assert [row.primary for row in rows] == [False, True, True, False, False, False]
    assert [row.export_key for row in rows] == [
        "master",
        "stem:vocals",
        "instrumental",
        "stem:drums",
        "stem:bass",
        "stem:other",
    ]
    assert [row.preview.key if row.preview is not None else None for row in rows] == [
        "original",
        f"{set_key}:vocals",
        f"{set_key}:instrumental",
        f"{set_key}:drums",
        f"{set_key}:bass",
        f"{set_key}:other",
    ]
    assert [row.label for row in rows] == [
        LabelRef(key=ORIGINAL_LABEL_KEY),
        LabelRef(key=role_label_key("vocals")),
        LabelRef(key=role_label_key("instrumental")),
        LabelRef(key=role_label_key("drums")),
        LabelRef(key=role_label_key("bass")),
        LabelRef(key=role_label_key("other")),
    ]


def test_a_six_stem_separation_adds_seven_rows_in_card_order(tmp_path: Path) -> None:
    service, store, track = _service(tmp_path)
    set_key, _hashes = _commit_separation(
        store,
        stems=("vocals", "drums", "bass", "other", "guitar", "piano"),
    )

    view = service.track_outputs(track, "original")

    rows = view.active.outputs
    assert [row.key for row in rows] == [
        "original",
        "vocals",
        "instrumental",
        "drums",
        "bass",
        "guitar",
        "piano",
        "other",
    ]
    assert [row.primary for row in rows] == [False, True, True, False, False, False, False, False]
    assert [row.export_key for row in rows] == [
        "master",
        "stem:vocals",
        "instrumental",
        "stem:drums",
        "stem:bass",
        "stem:guitar",
        "stem:piano",
        "stem:other",
    ]
    assert [row.preview.key if row.preview is not None else None for row in rows] == [
        "original",
        f"{set_key}:vocals",
        f"{set_key}:instrumental",
        f"{set_key}:drums",
        f"{set_key}:bass",
        f"{set_key}:guitar",
        f"{set_key}:piano",
        f"{set_key}:other",
    ]
    assert [row.label for row in rows] == [
        LabelRef(key=ORIGINAL_LABEL_KEY),
        LabelRef(key=role_label_key("vocals")),
        LabelRef(key=role_label_key("instrumental")),
        LabelRef(key=role_label_key("drums")),
        LabelRef(key=role_label_key("bass")),
        LabelRef(key=role_label_key("guitar")),
        LabelRef(key=role_label_key("piano")),
        LabelRef(key=role_label_key("other")),
    ]


def test_a_render_master_is_one_shifted_master_row(tmp_path: Path) -> None:
    service, store, track = _service(tmp_path)
    render_key = _commit_render(store, scope="original", semitones=3)

    view = service.track_outputs(track, render_key)

    assert [version.key for version in view.versions] == ["original", render_key]
    assert view.active is view.versions[1]
    assert view.fell_back is False
    assert view.active.scope is RenderScope.ORIGINAL
    assert view.active.semitones == 3
    assert view.active.stale is False
    assert view.active.label == LabelRef(key=RENDER_LABEL_KEY, context={"semitones": 3})
    rows = view.active.outputs
    assert [row.key for row in rows] == ["master"]
    row = rows[0]
    assert row.role == "original"
    assert row.primary is False
    assert row.label == LabelRef(key=SHIFTED_MASTER_LABEL_KEY)
    assert row.preview is not None
    assert row.preview.key == f"render:{render_key}:original"
    assert row.export_key == f"render:{render_key}:original"


def test_render_version_labels_distinguish_three_pairs_and_the_original(tmp_path: Path) -> None:
    service, store, track = _service(tmp_path)
    pitched = _commit_render(store, scope="original", semitones=3)
    pitched_slowed = _commit_render(
        store,
        scope="original",
        semitones=3,
        speed_percent=90,
        duration_s=200.0,
    )
    slowed = _commit_render(
        store,
        scope="original",
        semitones=0,
        speed_percent=90,
        duration_s=200.0,
    )

    view = service.track_outputs(track, "original")

    assert [version.key for version in view.versions] == [
        "original",
        pitched,
        pitched_slowed,
        slowed,
    ]
    assert [version.label.key for version in view.versions] == [
        ORIGINAL_LABEL_KEY,
        RENDER_LABEL_KEY,
        RENDER_SHIFT_SPEED_LABEL_KEY,
        RENDER_SPEED_LABEL_KEY,
    ]
    assert [(version.semitones, version.speed_percent) for version in view.versions] == [
        (0, 100),
        (3, 100),
        (3, 90),
        (0, 90),
    ]


def test_ab_version_is_the_newest_render_at_100_speed(tmp_path: Path) -> None:
    service, store, track = _service(tmp_path)
    _commit_render(
        store,
        scope="original",
        semitones=3,
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    newest_hundred = _commit_render(
        store,
        scope="original",
        semitones=-2,
        created_at=datetime(2026, 1, 2, tzinfo=UTC),
    )
    _commit_render(
        store,
        scope="original",
        semitones=0,
        speed_percent=90,
        duration_s=200.0,
        created_at=datetime(2026, 1, 3, tzinfo=UTC),
    )

    view = service.track_outputs(track, "original")

    assert view.latest is view.versions[-1]
    assert view.latest.speed_percent == 90
    assert view.ab_version is not None
    assert view.ab_version.key == newest_hundred


def test_ab_version_is_none_when_every_render_is_slowed(tmp_path: Path) -> None:
    service, store, track = _service(tmp_path)
    _commit_render(store, scope="original", semitones=3, speed_percent=90, duration_s=200.0)

    view = service.track_outputs(track, "original")

    assert view.latest is not None
    assert view.ab_version is None


def test_ab_version_is_none_for_an_original_only_track(tmp_path: Path) -> None:
    service, _store, track = _service(tmp_path)

    view = service.track_outputs(track, "original")

    assert view.ab_version is None


def test_a_speed_version_carries_its_pair_and_rendered_duration(tmp_path: Path) -> None:
    service, store, track = _service(tmp_path)
    render_key = _commit_render(
        store,
        scope="original",
        semitones=0,
        speed_percent=90,
        duration_s=200.0,
    )

    view = service.track_outputs(track, render_key)

    assert view.active.speed_percent == 90
    assert view.active.duration_s == 200.0
    assert view.versions[0].speed_percent == 100
    assert view.versions[0].duration_s == 180.0


@pytest.mark.parametrize("speed_percent", [0, 49, 151, 200])
def test_a_render_with_an_out_of_range_speed_is_not_a_version(
    tmp_path: Path,
    speed_percent: int,
) -> None:
    service, store, track = _service(tmp_path)
    _commit_render(store, scope="original", semitones=3, speed_percent=speed_percent)

    view = service.track_outputs(track, "original")

    assert [version.key for version in view.versions] == ["original"]


def test_a_version_one_render_uses_the_original_pair_and_track_duration(tmp_path: Path) -> None:
    service, store, track = _service(tmp_path)
    render_key = _commit_render(
        store,
        scope="original",
        semitones=3,
        schema_version=1,
    )

    view = service.track_outputs(track, render_key)

    assert view.active.speed_percent == 100
    assert view.active.duration_s == 180.0


def test_a_render_stems_version_orders_its_five_rows(tmp_path: Path) -> None:
    service, store, track = _service(tmp_path)
    render_key = _commit_render(store, scope="stems", semitones=-2)

    view = service.track_outputs(track, render_key)

    assert [version.key for version in view.versions] == ["original", render_key]
    assert view.active.scope is RenderScope.STEMS
    assert view.active.semitones == -2
    rows = view.active.outputs
    assert [row.key for row in rows] == [
        "vocals",
        "instrumental",
        "drums",
        "bass",
        "other",
    ]
    assert [row.role for row in rows] == [row.key for row in rows]
    assert [row.primary for row in rows] == [True, True, False, False, False]
    assert [row.label for row in rows] == [
        LabelRef(key=role_label_key("vocals")),
        LabelRef(key=role_label_key("instrumental")),
        LabelRef(key=role_label_key("drums")),
        LabelRef(key=role_label_key("bass")),
        LabelRef(key=role_label_key("other")),
    ]
    assert [row.preview.key if row.preview is not None else None for row in rows] == [
        f"render:{render_key}:vocals",
        f"render:{render_key}:instrumental",
        f"render:{render_key}:drums",
        f"render:{render_key}:bass",
        f"render:{render_key}:other",
    ]
    assert [row.export_key for row in rows] == [
        f"render:{render_key}:vocals",
        f"render:{render_key}:instrumental",
        f"render:{render_key}:drums",
        f"render:{render_key}:bass",
        f"render:{render_key}:other",
    ]


def test_a_six_stem_render_orders_its_own_roles_even_when_stale(tmp_path: Path) -> None:
    service, store, track = _service(tmp_path)
    six_stems = ("vocals", "drums", "bass", "other", "guitar", "piano")
    _set_key, first_hashes = _commit_separation(store, version="v1", stems=six_stems)
    render_key = _commit_render(
        store,
        scope="stems",
        semitones=3,
        inputs=first_hashes,
        roles=("vocals", "instrumental", "drums", "bass", "guitar", "piano", "other"),
    )
    _commit_separation(store, version="v1")

    view = service.track_outputs(track, render_key)

    assert view.active.stale is True
    assert [row.key for row in view.active.outputs] == [
        "vocals",
        "instrumental",
        "drums",
        "bass",
        "guitar",
        "piano",
        "other",
    ]


def test_a_four_stem_render_is_stale_against_a_six_stem_separation(tmp_path: Path) -> None:
    service, store, track = _service(tmp_path)
    _set_key, first_hashes = _commit_separation(store, version="v1")
    render_key = _commit_render(
        store,
        scope="stems",
        semitones=3,
        inputs=first_hashes,
    )
    _commit_separation(
        store,
        version="v1",
        stems=("vocals", "drums", "bass", "other", "guitar", "piano"),
    )

    view = service.track_outputs(track, render_key)

    assert view.active.stale is True


def test_render_versions_follow_original_oldest_first(tmp_path: Path) -> None:
    service, store, track = _service(tmp_path)
    first = _commit_render(
        store,
        scope="original",
        semitones=1,
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    second = _commit_render(
        store,
        scope="stems",
        semitones=2,
        created_at=datetime(2026, 1, 2, tzinfo=UTC),
    )

    view = service.track_outputs(track, second)

    assert [version.key for version in view.versions] == ["original", first, second]
    assert view.active is view.versions[2]
    assert view.fell_back is False


def test_a_missing_requested_version_falls_back_to_original(tmp_path: Path) -> None:
    service, store, track = _service(tmp_path)
    render_key = _commit_render(store, scope="original", semitones=3)

    missing = service.track_outputs(track, "render-gone")
    present = service.track_outputs(track, render_key)

    assert missing.fell_back is True
    assert missing.active is missing.versions[0]
    assert missing.active.key == "original"
    assert present.fell_back is False
    assert present.active.key == render_key


def test_a_stems_render_from_an_earlier_separation_is_stale(tmp_path: Path) -> None:
    service, store, track = _service(tmp_path)
    _set_key, first_hashes = _commit_separation(store, version="v1")
    render_key = _commit_render(
        store,
        scope="stems",
        semitones=3,
        inputs=first_hashes,
    )
    _commit_separation(store, version="v2")

    view = service.track_outputs(track, render_key)

    assert view.has_separation is True
    assert view.active.key == render_key
    assert view.active.stale is True


def test_a_missing_preview_keeps_its_row_and_export_key(tmp_path: Path) -> None:
    service, store, track = _service(tmp_path)
    _commit_separation(store, preview_roles=("instrumental", "drums", "bass", "other"))
    render_key = _commit_render(
        store,
        scope="stems",
        semitones=3,
        preview_roles=("vocals", "instrumental", "bass", "other"),
    )

    view = service.track_outputs(track, render_key)
    original_rows = view.versions[0].outputs
    render_rows = view.active.outputs

    assert original_rows[0].preview is not None
    assert original_rows[1].key == "vocals"
    assert original_rows[1].preview is None
    assert original_rows[1].export_key == "stem:vocals"
    assert original_rows[2].preview is not None
    assert render_rows[0].preview is not None
    assert render_rows[2].key == "drums"
    assert render_rows[2].preview is None
    assert render_rows[2].export_key == f"render:{render_key}:drums"
