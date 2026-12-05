"""The session-only Section is scoped to one Track and Output version.

The service owns the state so a version switch cannot resurrect a Section by
reading an older key. A Section is never persisted, manifested, or attached to a
Job; these tests drive only the in-memory seam.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from stemforge.application import WorkspaceService
from stemforge.domain.section import SECTION_MIN_SAMPLES, Section
from stemforge.platform.paths import AppPaths
from stemforge.settings import SettingsStore

pytestmark = pytest.mark.unit

TRACK = "track-section"
OTHER_TRACK = "track-section-other"
ORIGINAL = "original"
RENDER = "render-section"
START = 44_100 * 10
END = 44_100 * 20


def _service(tmp_path: Path) -> WorkspaceService:
    paths = AppPaths.for_home(tmp_path / "home").ensure()
    return WorkspaceService(SettingsStore(paths), paths=paths)


def test_a_new_session_has_no_section(tmp_path: Path) -> None:
    service = _service(tmp_path)

    assert service.section(TRACK, ORIGINAL) is None


def test_a_section_is_read_back_for_its_version_with_sample_and_display_values(
    tmp_path: Path,
) -> None:
    service = _service(tmp_path)
    section = Section(START, END)

    service.set_section(TRACK, ORIGINAL, section)

    view = service.section(TRACK, ORIGINAL)
    assert view is not None
    assert view.start_sample == START
    assert view.end_sample == END
    assert view.start_s == 10.0
    assert view.end_s == 20.0
    assert view.length_s == 10.0


def test_a_section_shorter_than_the_minimum_cannot_be_stored(tmp_path: Path) -> None:
    service = _service(tmp_path)
    service.set_section(TRACK, ORIGINAL, Section(START, END))

    with pytest.raises(ValueError, match="100 ms"):
        service.set_section(TRACK, ORIGINAL, Section(0, SECTION_MIN_SAMPLES - 1))

    stored = service.section(TRACK, ORIGINAL)
    assert stored is not None
    assert (stored.start_sample, stored.end_sample) == (START, END)


def test_reading_another_version_clears_the_old_section_instead_of_hiding_it(
    tmp_path: Path,
) -> None:
    service = _service(tmp_path)
    service.set_section(TRACK, ORIGINAL, Section(START, END))

    assert service.section(TRACK, RENDER) is None
    assert service.section(TRACK, ORIGINAL) is None


def test_reading_another_track_clears_the_old_section(tmp_path: Path) -> None:
    service = _service(tmp_path)
    service.set_section(TRACK, ORIGINAL, Section(START, END))

    assert service.section(OTHER_TRACK, ORIGINAL) is None
    assert service.section(TRACK, ORIGINAL) is None


def test_clearing_one_track_keeps_another_tracks_section(tmp_path: Path) -> None:
    service = _service(tmp_path)
    service.set_section(TRACK, ORIGINAL, Section(START, END))

    service.clear_section(OTHER_TRACK)
    assert service.section(TRACK, ORIGINAL) is not None

    service.clear_section(TRACK)
    assert service.section(TRACK, ORIGINAL) is None
