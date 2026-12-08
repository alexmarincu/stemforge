"""The shared mix-source resolver: Original and Stems Render versions.

The Mixer Preview and the future Mixdown Job must agree on which Stem masters
one Output version contributes, its Presentation gain, its duration, and the
input-set fingerprint. These tests pin that contract below the application
layer, with no user-visible change.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from tests.unit.artifact_fixtures import commit_source as _commit_source
from tests.unit.test_mix_preview_service import (
    FOUR_STEMS,
    SIX_STEMS,
    SOURCE_ID,
    _commit_render,
    _commit_separation,
    _deps,
)

from stemforge.application.collaborators.mix import MixPreviewService
from stemforge.artifacts import ArtifactStore, ManifestFile
from stemforge.pipeline.mix_source import (
    input_set_fingerprint,
    mix_source_roles,
    resolve_mix_source,
)
from stemforge.platform.paths import AppPaths

pytestmark = pytest.mark.unit

OTHER_SOURCE_ID = "source-other"
TRACK_DURATION_S = 180.0


def _store(tmp_path: Path) -> ArtifactStore:
    paths = AppPaths.for_home(tmp_path / "home").ensure()
    store = ArtifactStore(paths)
    _commit_source(store, SOURCE_ID)
    return store


def _resolve(store: ArtifactStore, version_key: str):
    return resolve_mix_source(
        store,
        source_id=SOURCE_ID,
        version_key=version_key,
        track_duration_s=TRACK_DURATION_S,
    )


@pytest.mark.parametrize(
    ("stems", "expected"),
    [
        (FOUR_STEMS, ("vocals", "drums", "bass", "other")),
        (SIX_STEMS, ("vocals", "drums", "bass", "guitar", "piano", "other")),
    ],
)
def test_the_original_version_resolves_the_separation_in_mixer_order(
    tmp_path: Path,
    stems: tuple[str, ...],
    expected: tuple[str, ...],
) -> None:
    store = _store(tmp_path)
    _commit_separation(store, stems=stems, gain_db=-1.5)

    source = resolve_mix_source(
        store,
        source_id=SOURCE_ID,
        version_key="original",
        track_duration_s=TRACK_DURATION_S,
    )

    separation = store.find_separation(SOURCE_ID)
    assert separation is not None
    assert source is not None
    assert source.version_key == "original"
    assert source.roles == expected
    assert "instrumental" not in source.roles
    assert source.masters == tuple((role, separation.path_for(role)) for role in expected)
    assert source.presentation_gain_db == -1.5
    assert source.duration_s == TRACK_DURATION_S


def test_the_original_version_has_no_source_without_a_separation(tmp_path: Path) -> None:
    store = _store(tmp_path)

    assert (
        resolve_mix_source(
            store,
            source_id=SOURCE_ID,
            version_key="original",
            track_duration_s=TRACK_DURATION_S,
        )
        is None
    )
    assert mix_source_roles(store, source_id=SOURCE_ID, version_key="original") == ()


def test_a_stems_render_resolves_its_own_recorded_masters_gain_and_duration(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    _commit_render(
        store,
        scope="stems",
        key="render-stems",
        gain_db=-2.0,
        duration_s=95.0,
    )

    source = resolve_mix_source(
        store,
        source_id=SOURCE_ID,
        version_key="render-stems",
        track_duration_s=TRACK_DURATION_S,
    )

    artifact = store.find_render("render-stems")
    assert artifact is not None
    assert source is not None
    assert source.version_key == "render-stems"
    assert source.roles == FOUR_STEMS
    assert source.masters == tuple((role, artifact.path_for(role)) for role in FOUR_STEMS)
    assert source.presentation_gain_db == -2.0
    assert source.duration_s == 95.0


def test_a_stems_render_falls_back_to_the_track_duration_when_it_records_none(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    _commit_render(store, scope="stems", key="render-stems")

    source = resolve_mix_source(
        store,
        source_id=SOURCE_ID,
        version_key="render-stems",
        track_duration_s=TRACK_DURATION_S,
    )

    assert source is not None
    assert source.duration_s == TRACK_DURATION_S


def test_a_render_from_another_source_has_no_mix_source(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _commit_render(
        store,
        scope="stems",
        key="render-other",
        source_id=OTHER_SOURCE_ID,
    )

    assert (
        resolve_mix_source(
            store,
            source_id=SOURCE_ID,
            version_key="render-other",
            track_duration_s=TRACK_DURATION_S,
        )
        is None
    )
    assert mix_source_roles(store, source_id=SOURCE_ID, version_key="render-other") == ()


def test_an_original_scope_render_has_no_mix_source(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _commit_render(store, scope="original", key="render-master")

    assert (
        resolve_mix_source(
            store,
            source_id=SOURCE_ID,
            version_key="render-master",
            track_duration_s=TRACK_DURATION_S,
        )
        is None
    )
    assert mix_source_roles(store, source_id=SOURCE_ID, version_key="render-master") == ()


def test_a_missing_stem_master_refuses_the_source_but_keeps_the_roles(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _commit_separation(store)
    separation = store.find_separation(SOURCE_ID)
    assert separation is not None
    vocals = separation.path_for("vocals")
    assert vocals is not None
    vocals.unlink()

    assert (
        resolve_mix_source(
            store,
            source_id=SOURCE_ID,
            version_key="original",
            track_duration_s=TRACK_DURATION_S,
        )
        is None
    )
    assert mix_source_roles(store, source_id=SOURCE_ID, version_key="original") == FOUR_STEMS


def test_a_stems_render_missing_a_master_refuses_the_source_but_keeps_the_roles(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    _commit_render(store, scope="stems", key="render-stems")
    artifact = store.find_render("render-stems")
    assert artifact is not None
    vocals = artifact.path_for("vocals")
    assert vocals is not None
    vocals.unlink()

    assert (
        resolve_mix_source(
            store,
            source_id=SOURCE_ID,
            version_key="render-stems",
            track_duration_s=TRACK_DURATION_S,
        )
        is None
    )
    assert mix_source_roles(store, source_id=SOURCE_ID, version_key="render-stems") == FOUR_STEMS


def test_the_fingerprint_is_stable_for_an_unchanged_set(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _commit_separation(store, gain_db=-1.5)

    first = _resolve(store, "original")
    second = _resolve(store, "original")

    assert first is not None
    assert second is not None
    assert first.fingerprint == second.fingerprint


def test_the_fingerprint_changes_when_a_separation_is_recommitted_with_new_hashes(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    _commit_separation(store, version="v1", gain_db=-1.0)
    before = _resolve(store, "original")
    _commit_separation(store, version="v2", gain_db=-1.0)
    after = _resolve(store, "original")

    assert before is not None
    assert after is not None
    assert before.fingerprint != after.fingerprint


def test_the_fingerprint_changes_when_the_set_gain_changes(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _commit_separation(store, version="v1", gain_db=-1.0)
    before = _resolve(store, "original")
    _commit_separation(store, version="v1", gain_db=-3.0)
    after = _resolve(store, "original")

    assert before is not None
    assert after is not None
    assert before.fingerprint != after.fingerprint


def test_the_fingerprint_changes_when_a_render_set_is_replaced(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _commit_render(store, scope="stems", key="render-a", gain_db=-1.0)
    _commit_render(store, scope="stems", key="render-b", gain_db=-1.0)

    before = _resolve(store, "render-a")
    after = _resolve(store, "render-b")

    assert before is not None
    assert after is not None
    assert before.fingerprint != after.fingerprint


def test_an_unrecorded_hash_still_resolves_and_yields_a_stable_fingerprint(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    _commit_separation(store, record_hashes=False)

    first = _resolve(store, "original")
    second = _resolve(store, "original")

    assert first is not None
    assert second is not None
    assert first.fingerprint
    assert first.fingerprint == second.fingerprint


def test_the_fingerprint_ignores_files_outside_the_mixed_roles() -> None:
    masters = tuple(
        ManifestFile(path=f"{role}.wav", role=role, sha256=f"{index:064x}")
        for index, role in enumerate(FOUR_STEMS, start=1)
    )
    previews = tuple(
        ManifestFile(path=f"{role}_preview.mp3", role=f"{role}_preview", sha256=f"{index:064x}")
        for index, role in enumerate(FOUR_STEMS, start=100)
    )

    assert input_set_fingerprint("original", FOUR_STEMS, -1.0, masters) == (
        input_set_fingerprint("original", FOUR_STEMS, -1.0, (*masters, *previews))
    )


def test_the_preview_service_resolves_through_the_shared_resolver(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, workspace, track = _deps(tmp_path)
    _commit_separation(store, gain_db=-1.0)
    calls: list[tuple[dict[str, object], object]] = []
    from stemforge.pipeline import mix_source as shared

    def spy(*_args: object, **kwargs: object):
        result = shared.resolve_mix_source(*_args, **kwargs)
        calls.append((kwargs, result))
        return result

    monkeypatch.setattr(
        "stemforge.application.collaborators.mix.resolve_mix_source",
        spy,
    )
    service = MixPreviewService(store, workspace, None)

    assert service.mix_preview_version_available(track, "original") is True

    assert calls
    kwargs, resolved = calls[-1]
    assert kwargs == {
        "source_id": SOURCE_ID,
        "version_key": "original",
        "track_duration_s": TRACK_DURATION_S,
    }
    assert resolved is not None
    assert resolved.roles == FOUR_STEMS
