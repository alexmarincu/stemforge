"""A Track's Output versions and ordered rows, joined once for the Outputs card."""

from __future__ import annotations

from stemforge.application.collaborators.preview import PreviewService
from stemforge.application.identity import separation_key
from stemforge.application.renders import RenderView, render_views
from stemforge.application.views import (
    OutputRowView,
    OutputVersion,
    PreviewTarget,
    TrackOutputView,
)
from stemforge.artifacts import ArtifactStore, SeparationArtifact
from stemforge.domain.display import (
    ORIGINAL_LABEL_KEY,
    SHIFTED_MASTER_LABEL_KEY,
    LabelRef,
    role_label_key,
)
from stemforge.domain.models import (
    NEUTRAL_SPEED_PERCENT,
    RenderScope,
    Track,
    duration_or,
)
from stemforge.domain.roles import PRIMARY_OUTPUT_ROLES, presentation_roles
from stemforge.pipeline.export_job import export_targets

ORIGINAL_VERSION_KEY = "original"
_ExportKey = tuple[str, str, str | None]


def track_output_view(
    *,
    artifacts: ArtifactStore,
    preview: PreviewService,
    track: Track,
    requested_version: str,
) -> TrackOutputView:
    """Build every Output version for one Track and select the effective one.

    The read is additive to the feature reads the cards and the Export sheet
    use: it composes them once so the page never re-derives the join. A
    ``requested_version`` that no longer resolves selects Original and reports
    ``fell_back``; a present version is returned even when its files are gone.
    """
    export_keys = _export_keys(artifacts, track)
    separation = artifacts.find_separation(track.source_id)
    original = _original_version(
        preview=preview,
        track=track,
        separation=separation,
        export_keys=export_keys,
    )
    versions = (
        original,
        *_render_versions(
            artifacts=artifacts,
            preview=preview,
            track=track,
            export_keys=export_keys,
        ),
    )
    active = next(
        (version for version in versions if version.key == requested_version),
        original,
    )
    return TrackOutputView(
        versions=versions,
        active=active,
        fell_back=active.key != requested_version,
        has_separation=separation is not None,
    )


def _original_version(
    *,
    preview: PreviewService,
    track: Track,
    separation: SeparationArtifact | None,
    export_keys: dict[_ExportKey, str],
) -> OutputVersion:
    previews = {target.key: target for target in preview.preview_targets(track.track_id)}
    rows = [
        OutputRowView(
            key=ORIGINAL_VERSION_KEY,
            role=ORIGINAL_VERSION_KEY,
            preview=previews.get(ORIGINAL_VERSION_KEY),
            export_key=export_keys.get(("master", ORIGINAL_VERSION_KEY, None)),
            primary=False,
            label=LabelRef(key=ORIGINAL_LABEL_KEY),
        )
    ]
    if separation is not None:
        set_key = separation_key(separation)
        for role in presentation_roles(separation.stem_roles):
            rows.append(
                OutputRowView(
                    key=role,
                    role=role,
                    preview=preview.separation_preview_target(track, set_key, role),
                    export_key=export_keys.get(("separation", role, None)),
                    primary=role in PRIMARY_OUTPUT_ROLES,
                    label=LabelRef(key=role_label_key(role)),
                )
            )
    return OutputVersion(
        key=ORIGINAL_VERSION_KEY,
        stale=False,
        scope=None,
        semitones=0,
        outputs=tuple(rows),
        speed_percent=NEUTRAL_SPEED_PERCENT,
        duration_s=track.duration_s,
        label=LabelRef(key=ORIGINAL_LABEL_KEY),
    )


def _render_versions(
    *,
    artifacts: ArtifactStore,
    preview: PreviewService,
    track: Track,
    export_keys: dict[_ExportKey, str],
) -> tuple[OutputVersion, ...]:
    return tuple(
        _render_version(view, track=track, preview=preview, export_keys=export_keys)
        for view in render_views(artifacts, track.source_id)
    )


def _render_version(
    view: RenderView,
    *,
    track: Track,
    preview: PreviewService,
    export_keys: dict[_ExportKey, str],
) -> OutputVersion:
    members = preview.render_member_targets(view)
    rows: tuple[OutputRowView, ...]
    if view.scope is RenderScope.ORIGINAL:
        rows = (
            _row(
                key="master",
                role=ORIGINAL_VERSION_KEY,
                member=members.get(ORIGINAL_VERSION_KEY),
                export_key=export_keys.get(
                    (view.scope.value, ORIGINAL_VERSION_KEY, view.artifact.render_key)
                ),
                primary=False,
                label_key=SHIFTED_MASTER_LABEL_KEY,
            ),
        )
    else:
        rows = tuple(
            _row(
                key=role,
                role=role,
                member=members.get(role),
                export_key=export_keys.get((view.scope.value, role, view.artifact.render_key)),
                primary=role in PRIMARY_OUTPUT_ROLES,
                label_key=role_label_key(role),
            )
            for role in presentation_roles(view.artifact.stem_roles)
        )
    return OutputVersion(
        key=view.artifact.render_key,
        stale=view.based_on_earlier_separation,
        scope=view.scope,
        semitones=view.semitones,
        outputs=rows,
        speed_percent=view.speed_percent,
        duration_s=duration_or(view.duration_s, track.duration_s),
        label=view.label,
    )


def _row(
    *,
    key: str,
    role: str,
    member: PreviewTarget | None,
    export_key: str | None,
    primary: bool,
    label_key: str,
) -> OutputRowView:
    return OutputRowView(
        key=key,
        role=role,
        preview=member,
        export_key=export_key,
        primary=primary,
        label=LabelRef(key=label_key),
    )


def _export_keys(artifacts: ArtifactStore, track: Track) -> dict[_ExportKey, str]:
    return {
        (target.scope, target.role, target.render_key): target.key
        for target in export_targets(artifacts, source_id=track.source_id, title=track.title)
    }
