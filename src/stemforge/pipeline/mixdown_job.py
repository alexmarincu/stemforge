"""Mixdown Job: one frozen balance, two stages, one committed file.

The first stage sums an Output version's float32 Stem masters under the frozen
Mixer gains and zero Presentation gain into a lossless staging mix. The second
feeds that mix through the shared Export encoder, which applies the Artifact
set's one Presentation gain after the optional Section cut, then tags, covers,
verifies, and commits the destination exactly as a full Export does (ADR 0025).
On request the encoder also peak-normalizes the derived copy; a full-file mix
reuses the post-gain sum peak stage one already measured, while a Section mix
measures the staged Section after the Artifact set's Presentation gain.

The Job verifies the input-set fingerprint before writing, refuses an empty
audible set, checks free space on both the staging and the destination volume,
and deletes the staging mix, the staged export, and any destination partial on
success, failure, and cancel. A Mixdown is a derived copy: no cache entry, no
Artifact manifest, and no file under the cache's ``tmp`` area remains.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from stemforge import errors
from stemforge.artifacts import (
    ArtifactStore,
    estimate_render_bytes,
    free_space_requirement,
    require_free_space,
)
from stemforge.domain.display import EXPORT_MIXDOWN_LABEL_KEY, LabelRef
from stemforge.domain.export_template import DEFAULT_EXPORT_FILENAME_TEMPLATE
from stemforge.domain.progress import (
    DETAIL_EXPORT_MIXING_STEMS,
    STAGE_EXPORT_MIXING,
    CodedText,
    context_progress,
)
from stemforge.domain.roles import audible_roles as shared_audible_roles
from stemforge.domain.section import Section
from stemforge.engines.media import ExportFormat, MediaTool, MixFormat, StemMixInput
from stemforge.errors import StemForgeError
from stemforge.jobs.job import JobContext
from stemforge.pipeline.export_job import (
    ExportResult,
    ExportTarget,
    PeakNormalization,
    encode_export_target,
    validated_section,
)
from stemforge.pipeline.export_names import (
    export_filename,
    render_export_base_name,
    section_suffix,
)
from stemforge.pipeline.mix_source import (
    ORIGINAL_VERSION,
    mix_measurement_identity,
    resolve_mix_source,
)

__all__ = [
    "MixdownChannel",
    "MixdownSnapshot",
    "run_mixdown_job",
]

STAGE_MIXING: Final = "Mixing"

_STAGE_CODE_BY_TEXT: Final[Mapping[str, str]] = {
    STAGE_MIXING: STAGE_EXPORT_MIXING,
}

_MIX_NAME: Final = "mixdown"


@dataclass(frozen=True, slots=True)
class MixdownChannel:
    """One Stem's frozen Mixer controls inside a Mixdown snapshot."""

    role: str
    gain_db: float
    muted: bool
    soloed: bool


@dataclass(frozen=True, slots=True)
class MixdownSnapshot:
    """The frozen inputs one Mixdown Job renders, independent of later edits.

    ``fingerprint`` covers the version's own Stem masters and its Presentation
    gain, so the Job can prove the input set has not changed since submission.
    ``channels`` is in source role order and owns the per-Stem Mixer gain, mute,
    and solo.
    """

    track_id: str
    source_id: str
    version_key: str
    title: str
    semitones: int
    speed_percent: int
    fingerprint: str
    duration_s: float
    channels: tuple[MixdownChannel, ...]
    section: Section | None = None

    @property
    def target_key(self) -> str:
        """The synthetic export target key the manifest records."""
        return f"mixdown:{self.version_key}"

    @property
    def measurement_identity(self) -> str:
        """The input set and balance this snapshot exports, as one digest.

        The Mixdown sheet compares this with the Preview's recorded measurement
        so a warning can only describe the frozen snapshot it will write.
        """
        return mix_measurement_identity(
            self.fingerprint,
            (
                (channel.role, channel.gain_db, channel.muted, channel.soloed)
                for channel in self.channels
            ),
        )

    @property
    def audible_roles(self) -> tuple[str, ...]:
        """The channels that sound, in channel order, under Mute/Solo."""
        return shared_audible_roles(
            (channel.role, channel.muted, channel.soloed) for channel in self.channels
        )

    @property
    def base_name(self) -> str:
        """The base name under the shipped default template."""
        return self.render_base_name()

    def render_base_name(self, template: str = DEFAULT_EXPORT_FILENAME_TEMPLATE) -> str:
        """Render this snapshot's facts through ``template``, without an extension.

        The optional Section supplies the ``{section}`` token.
        """
        suffix = (
            None
            if self.section is None
            else section_suffix(self.section.start_sample, self.section.end_sample)
        )
        return render_export_base_name(
            self.title,
            role="mixdown",
            semitones=self.semitones,
            speed_percent=self.speed_percent,
            section_suffix=suffix,
            template=template,
        )

    def file_name(
        self,
        suffix: str,
        *,
        collision: int = 1,
        template: str = DEFAULT_EXPORT_FILENAME_TEMPLATE,
    ) -> str:
        """The full name the final writer would use for this snapshot and format."""
        return export_filename(self.render_base_name(template), suffix, collision=collision)


def run_mixdown_job(
    ctx: JobContext,
    *,
    artifacts: ArtifactStore,
    media: MediaTool,
    snapshot: MixdownSnapshot,
    fmt: ExportFormat | str,
    destination_dir: Path,
    destination_name: str | None = None,
    template: str = DEFAULT_EXPORT_FILENAME_TEMPLATE,
    normalize: bool = False,
) -> ExportResult:
    """Render the frozen balance in two stages and commit one file.

    ``fmt``, ``destination_dir``, and ``destination_name`` are captured with the
    snapshot at submit time; the snapshot itself carries only the frozen audio
    inputs and Section. The Job re-resolves the mix source and fails
    ``export.mixdown_source_changed`` when its fingerprint no longer matches.
    ``normalize`` scales the written copy to the shared sample-peak target after
    the Section cut and the Artifact set's Presentation gain; without a Section
    it reuses stage one's post-gain sum peak, and with one the encoder measures
    the staged Section.
    """
    cancel = ctx.cancel
    log = ctx.log
    export_format = ExportFormat(fmt)
    emit = context_progress(ctx, _STAGE_CODE_BY_TEXT)
    cancel.check()

    resolved = resolve_mix_source(
        artifacts,
        source_id=snapshot.source_id,
        version_key=snapshot.version_key,
        track_duration_s=snapshot.duration_s,
    )
    if resolved is None:
        raise StemForgeError(
            errors.MEDIA_PROBE_FAILED,
            "the Mixdown source is no longer available",
            detail="mixdown",
            context={"source_id": snapshot.source_id, "version": snapshot.version_key},
        )
    if resolved.fingerprint != snapshot.fingerprint:
        raise StemForgeError(
            errors.EXPORT_MIXDOWN_SOURCE_CHANGED,
            "the Mixdown input set changed after it was queued",
            detail="fingerprint",
            context={
                "source_id": snapshot.source_id,
                "version": snapshot.version_key,
                "fingerprint": snapshot.fingerprint,
                "current": resolved.fingerprint,
            },
        )

    source = artifacts.find_source(snapshot.source_id)
    if source is None:
        raise StemForgeError(
            errors.MEDIA_PROBE_FAILED,
            "the Mixdown source is no longer available",
            detail="source",
            context={"source_id": snapshot.source_id},
        )

    by_role = {channel.role: channel for channel in snapshot.channels}
    covered = tuple(role for role in resolved.roles if role in by_role)
    sounding = shared_audible_roles(
        (role, by_role[role].muted, by_role[role].soloed) for role in covered
    )
    if not sounding:
        raise StemForgeError(
            errors.EXPORT_MIXDOWN_SILENT,
            "no Stem is audible in the Mixdown",
            detail="audible",
            context={"source_id": snapshot.source_id, "version": snapshot.version_key},
        )

    inputs = tuple(
        StemMixInput(
            role=role,
            master=path,
            gain_db=by_role[role].gain_db if role in by_role else 0.0,
            muted=by_role[role].muted if role in by_role else False,
            soloed=by_role[role].soloed if role in by_role else False,
        )
        for role, path in resolved.masters
    )
    masters = tuple(path for _, path in resolved.masters)
    section = validated_section(snapshot.section, duration_s=resolved.duration_s, path=masters[0])

    staging = artifacts.stage(ctx.job_id)
    try:
        require_free_space(
            staging,
            free_space_requirement(estimate_render_bytes(resolved.duration_s)),
        )
        cancel.check()
        emit(
            0.05,
            STAGE_MIXING,
            CodedText("mixing the Stems", code=DETAIL_EXPORT_MIXING_STEMS),
        )
        mixed = media.mix_stems(
            inputs,
            staging / f"{_MIX_NAME}.flac",
            presentation_gain_db=0.0,
            deferred_gain_db=resolved.presentation_gain_db,
            fmt=MixFormat.FLAC,
            cancel=cancel,
            log=log,
        )
        sum_peak_dbfs = mixed.peak_dbfs
        peak_dbfs = _post_gain_peak(sum_peak_dbfs, resolved.presentation_gain_db)
        # A Section's post-gain peak is only known once the encoder cuts it, so
        # the encoder measures there; a full mix already has its whole-version
        # post-gain peak and must not pay for a second measurement pass.
        normalization: PeakNormalization | None = None
        if normalize and snapshot.section is None:
            normalization = PeakNormalization.from_peak(peak_dbfs)
        measure_peak = normalize and snapshot.section is not None
        emit(
            0.45,
            STAGE_MIXING,
            CodedText("mixing the Stems", code=DETAIL_EXPORT_MIXING_STEMS),
        )

        target = ExportTarget(
            source_id=snapshot.source_id,
            key=snapshot.target_key,
            role="mixdown",
            path=mixed.path,
            gain_db=resolved.presentation_gain_db,
            semitones=snapshot.semitones,
            scope="mixdown",
            render_key=None if snapshot.version_key == ORIGINAL_VERSION else snapshot.version_key,
            title=snapshot.title,
            speed_percent=snapshot.speed_percent,
            duration_s=resolved.duration_s,
            label=LabelRef(key=EXPORT_MIXDOWN_LABEL_KEY),
        )
        return encode_export_target(
            ctx,
            artifacts=artifacts,
            media=media,
            source=source,
            target=target,
            fmt=export_format,
            destination_dir=destination_dir,
            destination_name=destination_name,
            section=section,
            template=template,
            progress=(0.45, 1.0),
            normalize=measure_peak,
            normalization=normalization,
            extra_manifest={
                "mixdown": {
                    "version": snapshot.version_key,
                    "fingerprint": snapshot.fingerprint,
                    "channels": [
                        {
                            "role": channel.role,
                            "gain_db": channel.gain_db,
                            "muted": channel.muted,
                            "soloed": channel.soloed,
                        }
                        for channel in inputs
                    ],
                    "sum_peak_dbfs": sum_peak_dbfs,
                    "peak_dbfs": peak_dbfs,
                    "clipping": peak_dbfs > 0.0,
                }
            },
            staging=staging,
        )
    finally:
        try:
            artifacts.discard_staging(ctx.job_id)
        except Exception:  # pragma: no cover - cleanup must not mask the result
            log.warning("could not discard mixdown staging for %s", ctx.job_id, exc_info=True)


def _post_gain_peak(peak_dbfs: float, gain_db: float) -> float:
    """The pre-encode peak after stage two applies the Presentation gain once.

    Digital silence stays ``-inf`` rather than becoming a NaN when the gain is
    added; a finite sum simply shifts by the gain in decibels.
    """
    if math.isinf(peak_dbfs):
        return peak_dbfs
    return peak_dbfs + gain_db
