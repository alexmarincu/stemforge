"""The application layer's public seam: one facade and the types the UI reads.

The UI imports only ``WorkspaceService`` and the view types from this package
(ADR 0013). Feature collaborators live under
:mod:`stemforge.application.collaborators` and are not part of the UI contract.
"""

from __future__ import annotations

from stemforge.engines.media import ExportFormat as ExportFormat
from stemforge.pipeline.export_job import ExportTarget as ExportTarget
from stemforge.pipeline.mixdown_job import MixdownChannel as MixdownChannel
from stemforge.pipeline.mixdown_job import MixdownSnapshot as MixdownSnapshot

from .service import ServiceEngines, WorkspaceService
from .views import (
    MAX_MIXER_GAIN_DB,
    MIN_MIXER_GAIN_DB,
    MIXER_GAIN_STEP_DB,
    ExportBatchItem,
    ExportBatchItemState,
    ExportBatchResult,
    ExportedFile,
    ExportFilenamePreview,
    ExportFilenamePreviewRow,
    ExportFilenameTemplateValidation,
    ImportedFile,
    JobKindValue,
    JobView,
    LicenceFiles,
    MixerChannelState,
    MixerState,
    MixPreviewStatus,
    MixPreviewTarget,
    OutputRowView,
    OutputVersion,
    PitchSet,
    PreflightCheckView,
    PreflightView,
    PreviewTarget,
    RemoveOutcome,
    RestoreCandidateView,
    RestoredTrackView,
    RestoreOfferView,
    RestoreOutcome,
    SavedOriginal,
    SectionView,
    SeparationModelView,
    SeparationSet,
    TrackOutputView,
    WaveformView,
)

__all__ = [
    "MAX_MIXER_GAIN_DB",
    "MIN_MIXER_GAIN_DB",
    "MIXER_GAIN_STEP_DB",
    "ExportBatchItem",
    "ExportBatchItemState",
    "ExportBatchResult",
    "ExportFilenamePreview",
    "ExportFilenamePreviewRow",
    "ExportFilenameTemplateValidation",
    "ExportFormat",
    "ExportTarget",
    "ExportedFile",
    "ImportedFile",
    "JobKindValue",
    "JobView",
    "LicenceFiles",
    "MixPreviewStatus",
    "MixPreviewTarget",
    "MixdownChannel",
    "MixdownSnapshot",
    "MixerChannelState",
    "MixerState",
    "OutputRowView",
    "OutputVersion",
    "PitchSet",
    "PreflightCheckView",
    "PreflightView",
    "PreviewTarget",
    "RemoveOutcome",
    "RestoreCandidateView",
    "RestoreOfferView",
    "RestoreOutcome",
    "RestoredTrackView",
    "SavedOriginal",
    "SectionView",
    "SeparationModelView",
    "SeparationSet",
    "ServiceEngines",
    "TrackOutputView",
    "WaveformView",
    "WorkspaceService",
]
