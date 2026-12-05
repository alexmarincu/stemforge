"""Read and write the Waveform JSON sidecars a Job stages with its Artifact set.

The sidecar contract lives in :mod:`stemforge.domain.waveform`; this module owns
the filesystem edges. Writes happen inside ``staging/<job_id>/`` before the
manifest is built, so the existing atomic promotion carries the sidecar with the
set (ADR 0012, ADR 0024).
"""

from __future__ import annotations

import errno
import json
import logging
from pathlib import Path

from stemforge import errors
from stemforge.domain.cancellation import CancelToken
from stemforge.domain.waveform import Waveform, parse_waveform_document, waveform_document
from stemforge.engines.media import MediaTool
from stemforge.errors import StemForgeError


def measure_and_write_waveform(
    media: MediaTool,
    master: Path,
    sidecar: Path,
    *,
    cancel: CancelToken,
    log: logging.Logger,
) -> float:
    """Measure one master once, write its envelope, and return the set peak.

    The returned overall peak feeds Presentation gain, so the sidecar and the
    set's gain share one decode. A measurement or write failure propagates and
    fails the Job, exactly as the hand-written call pairs did.
    """
    measurement = media.measure_waveform(master, cancel=cancel, log=log)
    write_waveform_sidecar(
        sidecar,
        Waveform(duration_s=measurement.duration_s, peaks=measurement.peaks),
    )
    return measurement.peak_dbfs


def write_waveform_sidecar(path: Path, waveform: Waveform) -> None:
    """Write one envelope as compact JSON, mapping a disk failure to a coded error."""
    document = waveform_document(waveform)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(document, separators=(",", ":"), allow_nan=False),
            encoding="utf-8",
        )
    except OSError as exc:
        code = (
            errors.STORAGE_DISK_FULL
            if exc.errno == errno.ENOSPC
            else errors.STORAGE_PERMISSION_DENIED
        )
        raise StemForgeError(
            code,
            "could not write the Waveform sidecar",
            retryable=True,
            detail=str(exc),
            context={"path": str(path), "errno": exc.errno},
        ) from exc


def read_waveform_sidecar(path: Path) -> Waveform | None:
    """Read one envelope, or ``None`` for a missing or malformed sidecar.

    A malformed sidecar is presentation data only: it never invalidates the set
    or raises into the page. The caller draws the placeholder instead.
    """
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except OSError, UnicodeDecodeError, json.JSONDecodeError:
        return None
    return parse_waveform_document(payload)
