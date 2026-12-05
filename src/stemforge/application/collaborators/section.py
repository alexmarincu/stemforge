"""The session-only Section, scoped to one Track and Output version.

The Section belongs to the selected Output version, not to one output row, so
switching the playing output keeps it. It is not persisted, manifested, or
cached. A read for another Track or version forgets the stored pair, which makes
returning to a previous version start clean instead of resurrecting a stale
Section.
"""

from __future__ import annotations

import threading

from stemforge.application.views import SectionView
from stemforge.domain.section import SECTION_MIN_SAMPLES, Section, section_length_samples


class SectionService:
    """Holds the one Section the current session may read."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._track_id: str | None = None
        self._version_key: str | None = None
        self._section: Section | None = None

    def section(self, track_id: str, version_key: str) -> SectionView | None:
        """The Section for this exact Track and version, forgetting any other pair."""
        with self._lock:
            if (track_id, version_key) != (self._track_id, self._version_key):
                self._forget()
                return None
            if self._section is None:
                return None
            return SectionView(
                start_sample=self._section.start_sample,
                end_sample=self._section.end_sample,
            )

    def set_section(self, track_id: str, version_key: str, section: Section) -> SectionView:
        """Store one Section for the version the user is looking at.

        The UI's placement and clamping already keep the 100 ms minimum; this
        boundary rejects a shorter raw value instead of trusting every caller.
        """
        if section_length_samples(section) < SECTION_MIN_SAMPLES:
            raise ValueError("a Section must be at least 100 ms long")
        with self._lock:
            self._track_id = track_id
            self._version_key = version_key
            self._section = section
            return SectionView(
                start_sample=section.start_sample,
                end_sample=section.end_sample,
            )

    def clear_section(self, track_id: str | None = None) -> None:
        """Remove the Section, or leave another Track's Section untouched."""
        with self._lock:
            if track_id is not None and track_id != self._track_id:
                return
            self._forget()

    def _forget(self) -> None:
        self._track_id = None
        self._version_key = None
        self._section = None
