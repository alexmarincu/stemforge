"""The workspace page: variant A rail-and-detail shell for the load workflow.

One window, a 292 px left rail (brand, Import audio, Tracks, Recent, cache footer)
and a main pane whose selected Track shows its source facts; with no selection
the main pane carries the empty state. One Job bar sits at the bottom of the
main pane. The page only reads immutable snapshots from ``WorkspaceService``;
every mutation goes through the service.

The Outputs card is the version authority: its tabs switch the artifact set, and
its rows are the only playable artifacts. Exactly one ``<audio>`` element serves
the whole page. Pitch and Separation contribute requests and job state only.
"""

from __future__ import annotations

import contextlib
import json
import math
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from functools import partial
from pathlib import Path
from typing import Final, Protocol

from nicegui import app, context, events, ui
from nicegui.client import Client
from nicegui.events import NativeEventArguments

from stemforge import __version__, errors, i18n
from stemforge.application import (
    ExportBatchItem,
    ExportBatchItemState,
    ExportBatchResult,
    JobView,
    MixerState,
    MixPreviewStatus,
    OutputRowView,
    OutputVersion,
    PitchSet,
    PreflightView,
    PreviewTarget,
    RestoreOfferView,
    SectionView,
    TrackOutputView,
    WaveformView,
    WorkspaceService,
)
from stemforge.domain.display import LabelRef, role_label_key
from stemforge.domain.models import (
    NEUTRAL_SPEED_PERCENT,
    JobKind,
    OriginKind,
    RenderScope,
    Track,
    duration_or,
)
from stemforge.domain.roles import ALL_STEM_ROLES, INSTRUMENTAL_ROLE, mixer_roles
from stemforge.domain.section import (
    SECTION_ARROW_SAMPLES,
    SECTION_DRAG_SAMPLES,
    SECTION_MIN_SAMPLES,
    SECTION_SAMPLE_RATE,
    SECTION_SHIFT_ARROW_SAMPLES,
    Section,
    SectionEdge,
    clamp_section,
    nudge_section_point,
    place_section_point,
    section_from_text,
)
from stemforge.errors import StemForgeError
from stemforge.integration.dialogs import (
    AudioFileDialog,
    FolderDialog,
    NativeFolderDialog,
    NativeSaveDialog,
    SaveAudioFileDialog,
    SaveRefusal,
    filter_drop_paths,
)
from stemforge.integration.shell import PathOpener
from stemforge.ui import formatting, theme
from stemforge.ui.announcements import JobAnnouncer
from stemforge.ui.components.about import AboutDialog
from stemforge.ui.components.diagnostics import (
    ClipboardWriter,
    DiagnosticsProvider,
    error_details,
)
from stemforge.ui.components.export import (
    ExportBatchNotice,
    ExportBatchSpec,
    ExportBatchStatusBar,
    ExportFailure,
    ExportNotice,
    ExportOpenOptions,
    ExportSheet,
    ExportSpec,
    ExportStatusBar,
    ExportSuccess,
    MixdownFailure,
    MixdownNotice,
    MixdownSpec,
    MixdownSuccess,
    SaveOriginalFailure,
    SaveOriginalNotice,
    SaveOriginalSpec,
    SaveOriginalStatusBar,
    SaveOriginalSuccess,
)
from stemforge.ui.components.mixer import MixerCard
from stemforge.ui.components.pitch import PitchCard
from stemforge.ui.components.section import SectionRow
from stemforge.ui.components.separation import SeparationCard
from stemforge.ui.components.settings import SettingsDialog
from stemforge.ui.components.shortcuts import ShortcutsDialog
from stemforge.ui.components.youtube import YouTubeRow
from stemforge.ui.failure import JobFailure
from stemforge.ui.semantics import (
    BUTTON_KEYS_JS,
    DIALOG_FOCUS_TRAP_JS,
    FOCUS_PRESERVATION_JS,
    aria_label,
    button_key_handler,
    dismiss_button,
    focus_key,
    heading,
    pressed,
    remember_view_state,
    restore_focus,
    titled_dialog,
)
from stemforge.ui.shortcuts import (
    AB_ORIGINAL,
    AB_RENDER,
    CLOSE_SHORTCUTS,
    MUTE,
    PLAY_OUTPUT,
    PLAY_PAUSE,
    SEEK,
    SEEK_FINE,
    SHORTCUTS_JS,
    SHOW_SHORTCUTS,
    SOLO,
    ShortcutDispatch,
    apply_hint,
)
from stemforge.ui.toast import toast

POLL_INTERVAL_S: Final = 0.4
# The elapsed label resolves to whole seconds; a slower clock keeps the transport
# readable without sending a server round trip for every timeupdate.
PLAYBACK_CLOCK_THROTTLE_S: Final = 1.0
RECENT_VISIBLE: Final = 3
# The visible A/B reason is referenced by the disabled B button's
# aria-describedby so the explanation survives every transport rebuild.
AB_REASON_ID: Final = "ab-reason"

# The played tint and playhead move on every media update; the server keeps the
# whole-second label and the native input's value. Keeping the drawing in CSS
# makes the strip smooth between throttled round trips without a JS clock.
PLAYBACK_PROGRESS_JS: Final = """
(event) => {
  const root = document.querySelector('.sf-waveform');
  if (root) {
    const duration = parseFloat(root.dataset.duration || '0');
    if (duration > 0) {
      const progress = Math.min(1, Math.max(0, event.target.currentTime / duration));
      root.style.setProperty('--sf-waveform-progress', String(progress));
    }
    // Keep the native input's live value in step with playback so an arrow-key
    // step starts from where the media clock is, not from the last click.
    const seek = root.querySelector('.sf-waveform-hit');
    if (seek) {
      const total = Math.max(0, Math.round(event.target.currentTime));
      const hours = Math.floor(total / 3600);
      const minutes = Math.floor((total % 3600) / 60);
      const seconds = String(total % 60).padStart(2, '0');
      const position = hours > 0
        ? `${hours}:${String(minutes).padStart(2, '0')}:${seconds}`
        : `${minutes}:${seconds}`;
      seek.value = String(Math.min(event.target.currentTime, parseFloat(seek.max)));
      seek.setAttribute('aria-valuetext', position);
    }
  }
  emit(event.target.currentTime);
}
"""
SEEK_PROGRESS_JS: Final = """
(event) => {
  const root = event.target.closest('.sf-waveform');
  const value = parseFloat(event.target.value);
  if (root) {
    const duration = parseFloat(root.dataset.duration || '0');
    if (duration > 0) {
      root.style.setProperty(
        '--sf-waveform-progress',
        String(Math.min(1, Math.max(0, value / duration)))
      );
    }
  }
  // The slider announces its own value while the audio clock is still idle;
  // keep the spoken time in step with the thumb instead of the stale render.
  const total = Math.max(0, Math.round(value));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const seconds = String(total % 60).padStart(2, '0');
  event.target.setAttribute(
    'aria-valuetext',
    hours > 0 ? `${hours}:${String(minutes).padStart(2, '0')}:${seconds}` : `${minutes}:${seconds}`
  );
  emit(value);
}
"""
# Play Section stops on the media clock, not the one-second timeupdate round
# trip, so the out point is not overshot by most of a second. It only pauses
# forward playback; it never seeks back, so it does not revive Loop's seam.
SECTION_PLAY_JS: Final = """
(event) => {
  const player = event.target;
  const marker = document.querySelector('.sf-section-play-marker');
  const stopAt = () => {
    const value = parseFloat(marker?.dataset.out || '0');
    return Number.isFinite(value) && value > 0 ? value : null;
  };
  if (stopAt() === null) return;
  if (window.sfSectionPlayFrame) cancelAnimationFrame(window.sfSectionPlayFrame);
  const tick = () => {
    const out = stopAt();
    if (out === null || player.paused || player.ended) {
      window.sfSectionPlayFrame = null;
      return;
    }
    if (player.currentTime >= out) {
      player.pause();
      if (player.currentTime > out) player.currentTime = out;
      window.sfSectionPlayFrame = null;
      const signal = document.querySelector('.sf-section-stop-signal');
      if (signal) signal.click();
      return;
    }
    window.sfSectionPlayFrame = requestAnimationFrame(tick);
  };
  window.sfSectionPlayFrame = requestAnimationFrame(tick);
}
"""
# A Section handle drags on the client and commits once on release: the transport
# is rebuilt by the server, so a per-pointermove round trip would drop the drag.
# The drag snaps to 10 ms and keeps the opposite edge at least 100 ms away; the
# server clamps again, so a hostile or rounded value cannot store a bad Section.
SECTION_DRAG_JS: Final = """
(event) => {
  const handle = event.currentTarget;
  const strip = handle === null || handle === undefined
    ? null
    : handle.closest('.sf-waveform');
  if (!strip) return;
  event.preventDefault();
  event.stopPropagation();
  const total = parseInt(strip.dataset.samples || '0', 10);
  if (!Number.isFinite(total) || total <= 0) return;
  const edge = handle.dataset.edge;
  const step = 441;
  const minimum = 4410;
  const opposite = edge === 'in' ? 'out' : 'in';
  const other = strip.querySelector(`.sf-waveform-handle.is-${opposite}`);
  const shade = strip.querySelector('.sf-waveform-section');
  const rect = strip.getBoundingClientRect();
  if (rect.width <= 0) return;
  const format = (sample) => {
    const totalMs = Math.round((sample * 1000) / 44100);
    const seconds = Math.floor(totalMs / 1000);
    const milliseconds = String(totalMs % 1000).padStart(3, '0');
    const hours = Math.floor(seconds / 3600);
    const minutes = Math.floor((seconds % 3600) / 60);
    const remainder = String(seconds % 60).padStart(2, '0');
    return hours > 0
      ? `${hours}:${String(minutes).padStart(2, '0')}:${remainder}.${milliseconds}`
      : `${minutes}:${remainder}.${milliseconds}`;
  };
  const oppositeSample = () => {
    if (!other) return edge === 'in' ? total : 0;
    const percent = parseFloat(other.style.left || '0');
    return Math.round((percent / 100) * total);
  };
  const clamp = (sample) => {
    const otherSample = oppositeSample();
    const lower = edge === 'in' ? 0 : otherSample + minimum;
    const upper = edge === 'in' ? otherSample - minimum : total;
    return Math.min(total, Math.max(0, Math.min(upper, Math.max(lower, sample))));
  };
  const place = (sample) => {
    const percent = (sample / total) * 100;
    const otherPercent = other ? parseFloat(other.style.left || '0') : 0;
    handle.style.left = `${percent}%`;
    if (shade) {
      shade.style.left = `${edge === 'in' ? percent : otherPercent}%`;
      shade.style.width = `${Math.max(0, Math.abs(percent - otherPercent))}%`;
    }
    handle.setAttribute('aria-valuenow', String(Math.round(sample / 44.1)));
    handle.setAttribute('aria-valuetext', format(sample));
  };
  const sampleAt = (clientX) => {
    const ratio = (clientX - rect.left) / rect.width;
    const sample = Math.round((Math.min(1, Math.max(0, ratio)) * total) / step) * step;
    return clamp(sample);
  };
  const move = (event) => {
    strip.classList.add('is-dragging');
    place(sampleAt(event.clientX));
  };
  const finish = (event) => {
    window.removeEventListener('pointermove', move);
    window.removeEventListener('pointerup', finish);
    window.removeEventListener('pointercancel', finish);
    strip.classList.remove('is-dragging');
    const sample = sampleAt(event.clientX);
    place(sample);
    emit(sample);
  };
  if (handle.focus) handle.focus();
  if (handle.setPointerCapture && event.pointerId !== undefined) {
    try { handle.setPointerCapture(event.pointerId); } catch (ignored) {}
  }
  window.addEventListener('pointermove', move);
  window.addEventListener('pointerup', finish);
  window.addEventListener('pointercancel', finish);
  move(event);
}
"""

WAVEFORM_VIEW_WIDTH: Final = 1_000.0
WAVEFORM_HEIGHT: Final = 36.0

# A canvas strip is one bitmap, so a page-wide repaint does not re-lay out a
# thousand-point path; the drawing only changes when a new transport arrives or
# the strip settles to a size. This is event-driven, not a frame loop.
WAVEFORM_DRAW_JS: Final = """
(() => {
  if (window.sfDrawWaveforms) return;
  const sfDrawWaveform = (canvas, peaks, dpr) => {
    const cssWidth = canvas.clientWidth;
    const cssHeight = canvas.clientHeight;
    // Before layout the strip has no size; the ResizeObserver draws it once
    // the browser has settled the real width and height.
    if (cssWidth <= 0 || cssHeight <= 0) return;
    const width = Math.round(cssWidth * dpr);
    const height = Math.round(cssHeight * dpr);
    canvas.width = width;
    canvas.height = height;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;
    ctx.clearRect(0, 0, width, height);
    ctx.fillStyle = getComputedStyle(canvas).color;
    const middle = height / 2;
    const reach = middle - dpr;
    const step = width / peaks.length;
    ctx.beginPath();
    ctx.moveTo(0, middle);
    peaks.forEach((peak, index) => {
      ctx.lineTo((index + 0.5) * step, middle - peak * reach);
    });
    for (let index = peaks.length - 1; index >= 0; index -= 1) {
      ctx.lineTo((index + 0.5) * step, middle + peaks[index] * reach);
    }
    ctx.closePath();
    ctx.fill();
  };
  const sfObservedStrips = new WeakSet();
  const sfResizeObserver = new ResizeObserver((entries) => {
    const dpr = window.devicePixelRatio || 1;
    for (const entry of entries) {
      const strip = entry.target;
      const peaks = JSON.parse(strip.dataset.peaks || '[]');
      strip.querySelectorAll('canvas.sf-waveform-canvas').forEach((canvas) => {
        sfDrawWaveform(canvas, peaks, dpr);
      });
    }
  });
  const sfObserveStrip = (strip) => {
    if (sfObservedStrips.has(strip)) return;
    sfObservedStrips.add(strip);
    sfResizeObserver.observe(strip);
  };
  const sfUnobserveStrips = (node) => {
    if (!(node instanceof Element)) return;
    const strips = [];
    if (node.matches('.sf-waveform[data-peaks]')) strips.push(node);
    node.querySelectorAll('.sf-waveform[data-peaks]').forEach((strip) => strips.push(strip));
    strips.forEach((strip) => {
      // A rebuilt transport replaces its strip; the observer must let the
      // removed canvas bitmaps go instead of retaining them for the page's life.
      sfResizeObserver.unobserve(strip);
      sfObservedStrips.delete(strip);
    });
  };
  window.sfDrawWaveforms = () => {
    const dpr = window.devicePixelRatio || 1;
    document.querySelectorAll('.sf-waveform[data-peaks]').forEach((strip) => {
      sfObserveStrip(strip);
      const peaks = JSON.parse(strip.dataset.peaks || '[]');
      strip.querySelectorAll('canvas.sf-waveform-canvas').forEach((canvas) => {
        sfDrawWaveform(canvas, peaks, dpr);
      });
    });
  };
  new MutationObserver((records) => {
    let needsDraw = false;
    for (const record of records) {
      if (record.type === 'attributes') {
        needsDraw = true;
        continue;
      }
      for (const node of record.removedNodes) {
        sfUnobserveStrips(node);
      }
      for (const node of record.addedNodes) {
        if (!(node instanceof Element)) continue;
        if (
          node.matches('.sf-waveform[data-peaks]') ||
          node.querySelector('.sf-waveform[data-peaks]')
        ) {
          needsDraw = true;
        }
      }
    }
    if (needsDraw) window.sfDrawWaveforms();
  }).observe(document.body, {
    childList: true,
    subtree: true,
    attributes: true,
    attributeFilter: ['data-peaks'],
  });
  window.sfDrawWaveforms();
})();
"""


def _waveform_amplitudes(waveform: WaveformView) -> list[float]:
    """One envelope normalised to the strip's drawable 0-1 range.

    Every non-silent envelope is scaled by its own loudest peak, so a quiet Stem
    fills the strip and a hot master scales down instead of clipping. The
    normalisation is draw-time only: the sidecar and the cache keep the measured
    linear amplitudes.
    """
    peaks = waveform.peaks or (0.0,)
    loudest = max(peaks)
    scale = 1.0 / loudest if loudest > 0.0 else 1.0
    return [round(min(1.0, max(0.0, peak * scale)), 4) for peak in peaks]


def _waveform_placeholder_markup() -> str:
    """The dashed baseline drawn when an output has no readable envelope."""
    middle = WAVEFORM_HEIGHT / 2
    return f'<line x1="0" y1="{middle}" x2="{WAVEFORM_VIEW_WIDTH}" y2="{middle}"/>'


SHELL_CSS: Final = (
    theme.TOKENS_CSS
    + """
.nicegui-content { padding: 0 !important; gap: 0 !important; align-items: stretch !important; }
.sf-primary-button { font-weight: 600; }
/* Quasar's .text-white is !important inside the quasar_importants layer, which
   beats an unlayered !important; the earlier overrides layer wins for important
   declarations, so filled primary and negative buttons keep the ink text. The
   same layering keeps notification text off white-on-state, and its actions
   (Quasar paints them with the amber primary) on the ink colour. */
@layer overrides {
  .q-btn.bg-primary,
  .q-btn.bg-negative,
  .q-notification.bg-primary,
  .q-notification.bg-positive,
  .q-notification.bg-negative,
  .q-notification.bg-warning,
  .q-notification.bg-info { color: var(--ink) !important; }
  .q-notification.bg-primary .q-btn,
  .q-notification.bg-positive .q-btn,
  .q-notification.bg-negative .q-btn,
  .q-notification.bg-warning .q-btn,
  .q-notification.bg-info .q-btn { color: var(--ink) !important; }
}
/* Neutral flat controls inherit the muted ink, not Quasar's
   blue primary; active tabs and A/B overrides below still win. */
.q-btn--flat { color: var(--muted); }
.q-btn--flat:hover { color: var(--text); }
/* Quasar's button focus helper is the hover and focus fill; its opacity fade
   promotes a composited layer and repaints the whole window. The non-animated
   overlay below paints the same fill inside the button's box. Other Quasar
   controls keep their own helper. */
.q-btn .q-focus-helper { display: none; }
.q-btn::after { content: ""; position: absolute; inset: 0; border-radius: inherit;
  background: transparent; pointer-events: none; }
.q-btn:not(.disabled):hover::after {
  background: color-mix(in srgb, currentColor 15%, transparent); }
.q-btn:not(.disabled):focus-visible::after {
  background: color-mix(in srgb, currentColor 22%, transparent); }
/* Quasar's focus fill is subtle on the dark palette; a ring makes the focused
   control identifiable on every surface, not only where the fill is visible. */
.q-btn:not(.disabled):focus-visible {
  outline: 2px solid var(--accent); outline-offset: 2px; }
/* Compact controls own their box through this class, not Quasar's size prop:
   size=sm writes an inline font-size that a stylesheet cannot override.
   Applied to controls marked ``sf-control``; other sm/dense buttons keep
   Quasar's sizing. */
.q-btn.sf-control { height: var(--control-h); min-height: var(--control-h);
  min-width: var(--control-min-w); padding: 0 var(--control-pad-x);
  font-size: var(--control-font); line-height: 1; }
.q-btn.sf-control--icon { width: var(--control-icon);
  min-width: var(--control-icon); height: var(--control-icon);
  min-height: var(--control-icon); padding: 0; }
.q-btn.sf-control--primary { height: var(--control-primary-h);
  min-height: var(--control-primary-h);
  min-width: var(--control-primary-min-w);
  padding: 0 var(--control-primary-pad-x);
  font-size: var(--control-primary-font); font-weight: 600; }
.sf-shell { display: grid; grid-template-columns: 292px minmax(0, 1fr);
  width: 100vw; height: 100vh; overflow: hidden; background: var(--bg); color: var(--text);
  font-family: Inter, system-ui, -apple-system, "Segoe UI", sans-serif; }
@media (max-width: 1149.98px) { .sf-shell { grid-template-columns: 260px minmax(0, 1fr); } }
.sf-rail { display: flex; flex-direction: column; min-height: 0;
  background: var(--rail); border-right: 1px solid var(--line); }
.sf-brand { display: flex; align-items: center; gap: 10px; padding: 16px 16px 10px; }
.sf-brand-mark { flex: none; }
.sf-brand-name { font-size: 15px; font-weight: 650; letter-spacing: -0.01em; }
.sf-brand-sub { font-size: 10.5px; color: var(--dim); }
.sf-add { padding: 4px 12px 0; display: flex; flex-direction: column; gap: 6px; }
.sf-add-hint { font-size: 10.5px; color: var(--dim); text-align: center; }
.sf-add-secondary { margin-top: 2px; }
.sf-tracks { flex: 1; min-height: 90px; overflow-y: auto; padding: 12px 8px 8px; }
.sf-rail-label { display: flex; justify-content: space-between; align-items: center;
  padding: 0 6px 6px; font-size: 10.5px; letter-spacing: 0.08em;
  text-transform: uppercase; color: var(--dim); font-weight: 600; }
.sf-rail-empty { padding: 4px 8px 8px; font-size: 11.5px; color: var(--dim); }
.sf-track { display: flex; align-items: center; gap: 9px; padding: 7px 7px;
  border: 1px solid transparent; border-radius: 8px; cursor: pointer; }
.sf-track:hover { background: var(--panel2); }
.sf-track.is-selected { background: var(--panel2); border-color: var(--line2); }
.sf-track-hit { display: flex; align-items: center; gap: 9px; flex: 1; min-width: 0;
  cursor: pointer; }
.sf-track-ic { width: 26px; height: 26px; flex: none; display: grid; place-items: center;
  border-radius: 6px; background: var(--panel2); color: var(--muted); font-size: 16px; }
.sf-track.is-selected .sf-track-ic { background: var(--accent-soft); color: var(--accent); }
.sf-track-main { min-width: 0; flex: 1; display: flex; flex-direction: column; gap: 1px; }
.sf-track-title { font-size: 12.5px; font-weight: 550; white-space: nowrap;
  overflow: hidden; text-overflow: ellipsis; max-width: 100%; }
.sf-track-meta { font-size: 10.5px; color: var(--dim); white-space: nowrap;
  overflow: hidden; text-overflow: ellipsis; max-width: 100%; }
.sf-dot { width: 7px; height: 7px; border-radius: 50%; background: var(--dim); flex: none; }
.sf-dot.is-ok { background: var(--good); }
.sf-dot.is-run { background: var(--accent); }
.sf-dot.is-bad { background: var(--bad); }
.sf-track-remove { opacity: 0; }
.sf-track:hover .sf-track-remove, .sf-track.is-selected .sf-track-remove { opacity: 1; }
/* Focus lands on the row and its buttons, so the remove control must be visible
   for keyboard users before it is pressed, not only under the pointer. */
.sf-track:focus-within .sf-track-remove,
.sf-track-remove:focus-visible { opacity: 1; }
.sf-track-hit:focus-visible, .sf-recent-hit:focus-visible,
.sf-dropzone:focus-visible {
  outline: 2px solid var(--accent); outline-offset: 2px; }
/* A heading is the same box as the label it replaces; the browser's default
   margins and font would move every card title. */
:where(h1, h2, h3, h4, h5, h6) { margin: 0; }
.sf-recent { padding: 10px 8px 6px; border-top: 1px solid var(--line);
  flex: 0 1 auto; min-height: 0; max-height: 38vh; overflow-y: auto; }
.sf-recent-row { display: flex; align-items: center; gap: 5px; padding: 2px 0;
  border-radius: 6px; min-width: 0; }
.sf-recent-hit { display: flex; align-items: center; gap: 7px; padding: 3px 7px;
  border-radius: 6px; cursor: pointer; min-width: 0; flex: 1; }
.sf-recent-hit:hover { background: var(--panel2); }
/* Unavailable keeps full-opacity text and names its state; a fade would leave
   the 10 px metadata below AA while the row stays clickable to retry. */
.sf-recent-row.is-missing .sf-recent-title,
.sf-recent-row.is-off .sf-recent-title { color: var(--muted); }
.sf-recent-row.is-missing .sf-recent-meta { color: var(--bad-dim); }
.sf-recent-row.is-off .sf-recent-meta { color: var(--warn); }
.sf-recent-hit.is-disabled { cursor: default; }
.sf-recent-title { flex: 1; min-width: 0; font-size: 11.5px; white-space: nowrap;
  overflow: hidden; text-overflow: ellipsis; }
.sf-recent-meta { font-size: 10px; color: var(--dim); flex: none; }
.sf-foot { border-top: 1px solid var(--line); padding: 10px 14px 12px;
  flex: none; display: flex; flex-direction: column; gap: 7px; }
.sf-cache-line { display: flex; justify-content: space-between; font-size: 10.5px;
  color: var(--muted); }
.sf-bar { height: 4px; border-radius: 999px; background: var(--line); overflow: hidden; }
.sf-bar > i { display: block; height: 100%; background: var(--accent); border-radius: inherit; }
.sf-foot-line { display: flex; justify-content: space-between; align-items: center; }
.sf-fineprint { font-size: 10px; color: var(--dim); }
.sf-main { display: flex; flex-direction: column; min-width: 0; height: 100vh;
  background: var(--bg); }
.sf-scroll { flex: 1; min-height: 0; overflow-y: auto; padding: 24px 28px 28px;
  display: flex; flex-direction: column; }
.sf-notice-slot { flex: none; }
.sf-detail-slot { flex: 1 0 auto; display: flex; flex-direction: column; }
.sf-empty { flex: 1; display: flex; align-items: center; justify-content: center; }
.sf-empty-card { width: min(560px, 100%); display: flex; flex-direction: column; gap: 14px; }
.sf-empty-title { font-size: 24px; font-weight: 650; letter-spacing: -0.02em; }
.sf-lede { font-size: 13px; color: var(--muted); }
.sf-dropzone { display: flex; flex-direction: column; align-items: center; gap: 6px;
  padding: 30px 20px; border: 1px dashed var(--line2); border-radius: var(--radius);
  background: var(--well); cursor: pointer; text-align: center; }
.sf-dropzone:hover { border-color: var(--accent-line); background: var(--panel2); }
.sf-dropzone.is-disabled { opacity: 0.55; cursor: default; }
.sf-drop-icon { color: var(--muted); }
.sf-drop-title { font-size: 13px; font-weight: 600; }
.sf-drop-sub { font-size: 11.5px; color: var(--muted); }
.sf-or { display: flex; align-items: center; gap: 10px; font-size: 10.5px;
  letter-spacing: 0.08em; text-transform: uppercase; color: var(--dim); }
.sf-or::before, .sf-or::after { content: ""; height: 1px; background: var(--line); flex: 1; }
.sf-yt { display: flex; flex-direction: column; gap: 7px; }
.sf-yt-row { display: flex; align-items: stretch; gap: 8px; }
.sf-yt-input { flex: 1; min-width: 0; }
.sf-yt-button { flex: none; }
.sf-yt-error { font-size: 11.5px; color: var(--bad-text); }
.sf-yt-status { font-size: 11.5px; color: var(--good); }
.sf-yt-disclaimer { font-size: 11px; color: var(--dim); line-height: 1.45; }
.sf-setting-row { display: flex; align-items: center; justify-content: space-between;
  gap: 16px; padding: 8px 0; }
.sf-about-mark { flex: none; }
.sf-setting-main { display: flex; flex-direction: column; gap: 2px; }
.sf-setting-label { font-size: 12.5px; font-weight: 550; }
.sf-field-error { color: var(--bad-text); }
.sf-licence-text { max-height: 58vh; overflow: auto; margin: 8px 0 0; padding: 12px;
  border: 1px solid var(--line); border-radius: 8px; background: var(--bg);
  color: var(--text); font-size: 11px; line-height: 1.45;
  font-family: var(--mono); white-space: pre-wrap; }
.sf-detail { display: flex; flex-direction: column; gap: 18px; max-width: 980px; }
.sf-head { display: flex; align-items: flex-start; justify-content: space-between;
  gap: 16px; }
.sf-head-actions { display: flex; align-items: center; gap: 2px; flex: none; }
.sf-two-up { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
  gap: 18px; align-items: start; }
@media (max-width: 1149.98px) { .sf-two-up { grid-template-columns: minmax(0, 1fr); } }
.sf-title { font-size: 19px; font-weight: 650; letter-spacing: -0.01em; }
.sf-detail-meta { font-size: 11.5px; color: var(--muted); display: flex;
  flex-wrap: wrap; gap: 6px; }
.sf-card { border: 1px solid var(--line); border-radius: var(--radius);
  background: var(--panel); padding: 16px; color: var(--text); }
/* Quasar gives every q-card a drop shadow; the shell is flat, so a dialog
   card cancels it while section cards never had one. */
.q-card.sf-card { box-shadow: none; }
.sf-youtube-modal { width: min(560px, 94vw); }
.sf-restore-modal { width: min(560px, 94vw); }
.sf-restore-list { display: flex; flex-direction: column; gap: 2px;
  max-height: min(55vh, 440px); overflow-y: auto; padding-right: 4px; }
.sf-restore-row { display: flex; align-items: center; gap: 8px; }
.sf-restore-icon { flex: none; color: var(--dim); }
.sf-restore-title { flex: 1; min-width: 0; font-size: 12.5px;
  overflow-wrap: anywhere; }
.sf-card-title { font-size: 10.5px; text-transform: uppercase; letter-spacing: 0.08em;
  color: var(--dim); font-weight: 600; margin-bottom: 10px; }
.sf-kbd { display: inline-flex; align-items: center; justify-content: center;
  box-sizing: border-box; min-width: 18px; height: 20px; padding: 0 5px;
  border: 1px solid var(--line); border-radius: 4px; background: var(--well);
  color: var(--text); font-family: var(--mono); font-size: 10.5px; line-height: 1; }
.sf-shortcuts { width: min(520px, 92vw); }
.sf-shortcuts .sf-card-title { margin-top: 12px; margin-bottom: 4px; }
.sf-shortcut-row { display: flex; align-items: center; justify-content: space-between;
  gap: 7px; padding: 4px 0; }
.sf-shortcut-action { font-size: 12px; color: var(--text); }
.sf-shortcut-keys { display: flex; align-items: center; justify-content: flex-end;
  flex-wrap: wrap; gap: 4px; }
.sf-card-head { display: flex; align-items: center; justify-content: space-between;
  gap: 12px; margin-bottom: 10px; }
.sf-card-head .sf-card-title { margin-bottom: 0; }
.sf-fact { display: flex; gap: 16px; font-size: 12px; padding: 3px 0; }
.sf-fact-key { width: 100px; color: var(--dim); flex: none; }
.sf-fact-value { color: var(--text); min-width: 0; overflow-wrap: anywhere; }
.sf-sigpath { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; font-size: 11px; }
.sf-chip { display: inline-flex; gap: 6px; align-items: center; padding: 4px 9px;
  border: 1px solid var(--line2); border-radius: 999px; color: var(--muted); }
.sf-chip b { color: var(--text); font-weight: 600; }
.sf-chip.is-done { border-color: var(--good-line); color: var(--good); }
.sf-notice { border: 1px solid var(--bad-line); background: var(--bad-bg); border-radius: 10px;
  padding: 12px 14px; display: flex; flex-direction: column; gap: 5px; margin-bottom: 16px; }
.sf-notice-headline { font-size: 12.5px; font-weight: 600; color: var(--bad-text); }
.sf-notice-action { font-size: 11.5px; color: var(--bad-action); }
.sf-notice-detail { font-size: 10.5px; color: var(--bad-dim); font-family: var(--mono); }
.sf-details { width: 100%; }
.sf-details .q-expansion-item__container { font-size: 11px; color: var(--muted); }
.sf-details-actions { display: flex; flex-wrap: wrap; gap: 4px; margin-top: 4px; }
.sf-diagnostics { width: min(720px, 94vw); display: flex; flex-direction: column; gap: 10px; }
.sf-diagnostics-text { width: 100%; font-family: var(--mono); font-size: 11px; }
.sf-diagnostics-text textarea { min-height: 42vh; white-space: pre; }
.sf-banner { display: flex; align-items: center; gap: 10px; padding: 10px 14px;
  background: var(--warn-bg); border-bottom: 1px solid var(--warn-line);
  color: var(--warn); font-size: 12px; }
.sf-jobbar { flex: none; min-height: 44px; display: flex; align-items: center; gap: 12px;
  padding: 6px 16px; background: var(--rail); border-top: 1px solid var(--line); }
.sf-job-text { font-size: 11.5px; color: var(--text); white-space: nowrap;
  overflow: hidden; text-overflow: ellipsis; min-width: 0; max-width: 42%; }
.sf-job-detail { font-size: 10.5px; color: var(--dim); white-space: nowrap;
  overflow: hidden; text-overflow: ellipsis; max-width: 34%; flex: 0 1 auto; }
.sf-job-progress { flex: 1; min-width: 80px; }
.sf-job-pct { font-size: 10.5px; color: var(--dim); font-family: var(--mono);
  width: 38px; }
.sf-banner-degraded { background: var(--warn-bg); border-bottom: 1px solid var(--warn-line); }
.sf-banner-text { display: flex; flex-direction: column; gap: 2px; min-width: 0; }
.sf-banner-headline { font-size: 12px; font-weight: 600; }
.sf-banner-hint { font-size: 10.5px; color: var(--warn); }
.sf-transport { display: flex; align-items: center; gap: 14px; padding: 12px 14px;
  background: var(--panel); border: 1px solid var(--line); border-radius: var(--radius); }
.sf-play-lg { width: 42px; min-width: 42px; height: 42px; }
.sf-play-lg .q-icon { font-size: 20px; }
.sf-transport-main { min-width: 0; flex: 1; display: flex; flex-direction: column; gap: 7px; }
.sf-transport-line { display: flex; align-items: baseline; gap: 8px; min-width: 0; }
.sf-now-title { flex: 1; min-width: 0; font-size: 12.5px; font-weight: 600;
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.sf-transport-time { flex: none; display: flex; align-items: baseline; gap: 4px;
  font-size: 10.5px; color: var(--dim); font-family: var(--mono); }
.sf-time-part { display: inline; }
.sf-progress { width: 100%; }
.sf-progress .q-slider { color: var(--accent); }
.sf-progress .q-slider__track-container--h { padding: 0; }
.sf-progress .q-slider__track { background: var(--line) !important; border-radius: 999px; }
.sf-progress .q-slider__selection { border-radius: inherit; }
.sf-waveform { position: relative; width: 100%; height: 36px; }
.sf-waveform-svg { display: block; width: 100%; height: 36px; }
.sf-waveform-canvas { display: block; width: 100%; height: 36px; color: var(--line2); }
.sf-waveform-played { position: absolute; inset: 0; color: var(--accent);
  clip-path: inset(0 calc(100% - var(--sf-waveform-progress, 0) * 100%) 0 0);
  /* One media update lands every ~266 ms on this host; bridging it keeps the
     played edge and playhead gliding instead of standing still between events. */
  transition: clip-path 260ms linear; }
.sf-waveform-playhead { position: absolute; top: 0; bottom: 0; width: 2px;
  left: calc(var(--sf-waveform-progress, 0) * 100%); transform: translateX(-1px);
  background: var(--accent); transition: left 260ms linear; pointer-events: none;
  z-index: 2; }
.sf-waveform-section { position: absolute; top: 0; bottom: 0;
  left: calc(var(--sf-section-in, 0) * 100%);
  width: calc((var(--sf-section-out, 0) - var(--sf-section-in, 0)) * 100%);
  background: var(--accent-soft); border-left: 1px solid var(--accent-line);
  border-right: 1px solid var(--accent-line); pointer-events: none; }
.sf-waveform.is-unset .sf-waveform-section { display: none; }
.sf-waveform-handle { position: absolute; top: -2px; bottom: -2px; width: 8px;
  margin: 0; padding: 0; border: 0; background: transparent; cursor: ew-resize;
  transform: translateX(-50%); touch-action: none; user-select: none; z-index: 3; }
.sf-waveform-handle::before { content: ""; position: absolute; left: 50%; top: 0;
  bottom: 0; width: 2px; transform: translateX(-50%); background: var(--accent);
  border-radius: 999px; }
.sf-waveform-handle::after { content: ""; position: absolute; inset: 0 -6px; }
.sf-waveform-handle.is-ghost::before { background: var(--dim); opacity: 0.65; }
.sf-waveform-handle:focus-visible { outline: 2px solid var(--accent);
  outline-offset: 2px; border-radius: 4px; }
.sf-waveform.is-dragging { cursor: ew-resize; }
.sf-waveform-hit { position: absolute; inset: 0; width: 100%; height: 100%; margin: 0;
  padding: 0; opacity: 0; cursor: pointer; z-index: 1; }
.sf-waveform:focus-within { outline: 2px solid var(--accent);
  outline-offset: 2px; border-radius: 4px; }
.sf-waveform-hit:disabled { cursor: default; }
.sf-waveform.is-placeholder .sf-waveform-svg line { stroke: var(--line2);
  stroke-width: 1.5; stroke-dasharray: 4 5; }
.sf-waveform.is-mix .sf-waveform-canvas { opacity: 0.45; }
.sf-transport-right { display: flex; align-items: center; gap: 8px; flex: none; }
.sf-section-row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap;
  min-height: 32px; }
.sf-section-title { font-size: 10.5px; font-weight: 600; letter-spacing: 0.08em;
  text-transform: uppercase; color: var(--dim); }
.sf-section-field { display: flex; align-items: center; gap: 5px; min-width: 0; }
.sf-section-label { font-size: 10.5px; color: var(--dim); }
.sf-section-input { width: 74px; height: var(--control-h); padding: 2px 6px;
  border: 1px solid var(--line2); border-radius: 6px; background: var(--well);
  color: var(--text); font-family: var(--mono); font-size: 11px; }
.sf-section-input::placeholder { color: var(--dim); }
.sf-section-input:hover { border-color: var(--line-hover); }
.sf-section-input:focus { outline: 2px solid var(--accent); outline-offset: 1px;
  border-color: var(--accent-line); }
.sf-section-length { display: flex; align-items: baseline; gap: 5px; }
.sf-section-value { min-width: 56px; font-family: var(--mono); font-size: 10.5px;
  color: var(--muted); }
.sf-section-clear { margin-left: auto; }
.sf-ab { display: inline-flex; align-items: center; gap: 2px; padding: 2px;
  background: var(--well); border: 1px solid var(--line); border-radius: 8px; }
.sf-ab-label { font-size: 9.5px; letter-spacing: 0.08em; text-transform: uppercase;
  color: var(--dim); padding: 0 5px; }
.sf-ab .q-btn { border-radius: 6px; }
.sf-ab .q-btn.is-active { background: var(--accent-soft); color: var(--accent);
  box-shadow: inset 0 0 0 1px var(--accent-line); }
.sf-mixer { display: flex; flex-direction: column; gap: 0; }
.sf-mixer-head { display: flex; align-items: center; justify-content: space-between;
  flex-wrap: wrap; gap: 12px; margin-bottom: 4px; }
.sf-mixer-head .sf-card-title { margin-bottom: 0; }
.sf-mixer-badge { display: inline-flex; align-items: center; gap: 6px; }
.sf-mixer-error { flex-basis: 100%; display: flex; align-items: center;
  justify-content: space-between; gap: 12px; padding-top: 4px; }
.sf-mixer-error-copy { display: flex; flex-direction: column; gap: 2px; min-width: 0; }
.sf-mixer-row { display: flex; align-items: center; gap: 10px; min-height: 40px;
  padding-left: 10px; border-top: 1px solid var(--line); }
.sf-mixer-row:first-of-type { border-top: 0; }
.sf-mixer-stem { flex: 1; min-width: 0; font-size: 12.5px; font-weight: 550; }
.sf-mixer-ms { display: inline-flex; align-items: center; gap: 2px; flex: none; }
.sf-mixer-gain { flex: 1; min-width: 80px; }
.sf-mixer-gain .q-slider { color: var(--accent); }
.sf-mixer-gain .q-slider__track { background: var(--line) !important; border-radius: 999px; }
.sf-mixer-db { width: 46px; flex: none; font-size: 10.5px; font-family: var(--mono);
  color: var(--dim); text-align: right; }
.q-btn.sf-mixer-toggle.is-active { background: var(--accent-soft); color: var(--accent);
  box-shadow: inset 0 0 0 1px var(--accent-line); }
.sf-mixer.is-updating .sf-mixer-badge { color: var(--accent); }
.sf-mixer.is-clipping .sf-mixer-badge { color: var(--bad-text); }
.sf-mixer-row.is-muted .sf-mixer-stem { color: var(--dim); }
.sf-mixer-row.is-soloed .sf-mixer-stem { color: var(--accent); }
.sf-mixer-row.is-selected { box-shadow: inset 2px 0 0 var(--accent); }
.sf-stepper { display: inline-flex; align-items: center; gap: 8px; }
.sf-semi { min-width: 86px; text-align: center; display: flex; flex-direction: column;
  gap: 1px; padding: 4px 10px; border: 1px solid var(--line2); border-radius: 10px;
  background: var(--well); }
.sf-semi-value { font-size: 20px; font-weight: 650; line-height: 1.15;
  font-family: var(--mono); }
.sf-semi-unit { font-size: 9.5px; color: var(--dim); text-transform: uppercase;
  letter-spacing: 0.08em; }
.sf-pitch-status { font-size: 11.5px; color: var(--muted); margin: 8px 0 2px; }
.sf-speed { display: flex; flex-direction: column; gap: 2px; margin-top: 10px; }
.sf-speed-head { display: flex; align-items: baseline; justify-content: space-between;
  gap: 8px; }
.sf-speed-value { font-family: var(--mono); font-size: 12.5px; font-weight: 600; }
.sf-speed-slider { margin: 0 0 2px; }
.sf-speed-presets { display: flex; flex-wrap: wrap; gap: 4px; }
.q-btn.sf-speed-preset { height: 20px; min-height: 20px; padding: 0 6px;
  font-size: 10px; line-height: 1; color: var(--dim);
  font-family: var(--mono); }
.q-btn.sf-speed-preset.is-active { background: var(--accent-soft);
  border: 1px solid var(--accent-line); color: var(--accent); }
.sf-versions { display: flex; flex-direction: column; gap: 5px; margin-top: 12px; }
.sf-versions-label { font-size: 10px; color: var(--dim); text-transform: uppercase;
  letter-spacing: 0.08em; font-weight: 600; }
.sf-tabs { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }
.sf-version-tab { border: 1px solid var(--line2); border-radius: 999px;
  color: var(--muted); }
.sf-version-tab.is-active { background: var(--accent-soft);
  border-color: var(--accent-line); color: var(--accent); }
.sf-version-tab.is-stale { border-style: dashed; color: var(--warn); }
.sf-version-tab.is-stale.is-active { background: var(--accent-soft); color: var(--accent); }
.sf-model-choice-row { display: flex; flex-direction: column; gap: 6px; margin: 10px 0 12px; }
.sf-model-choices { display: flex; flex-wrap: wrap; gap: 6px; }
.sf-model-choice { border: 1px solid var(--line2); border-radius: 999px;
  color: var(--muted); }
.sf-model-choice.is-active { background: var(--accent-soft);
  border-color: var(--accent-line); color: var(--accent); }
.sf-output-row { display: flex; align-items: center; gap: 9px; min-height: 40px;
  padding: 4px 0; border-top: 1px solid var(--line); }
.sf-output-row:first-of-type { border-top: 0; }
.sf-output-row.is-playing { background: var(--panel2); border-radius: 8px; }
.sf-output-main { flex: 1; min-width: 0; display: flex; align-items: center; gap: 7px;
  flex-wrap: wrap; }
.sf-output-name { font-size: 12.5px; font-weight: 550; }
.sf-output-badges { display: inline-flex; align-items: center; flex-wrap: wrap; gap: 4px; }
.sf-output-repair { display: flex; align-items: center; gap: 6px; flex-wrap: wrap;
  flex-basis: 100%; font-size: 10.5px; color: var(--warn); }
.sf-output-duration { font-size: 10.5px; color: var(--dim); font-family: var(--mono); }
.sf-output-row.is-unavailable .sf-output-name { color: var(--bad-dim); }
.sf-placeholder { display: flex; align-items: center; gap: 9px; min-height: 40px;
  padding: 3px 10px; margin-top: 4px; border: 1px dashed var(--line2); border-radius: 8px;
  color: var(--muted); font-size: 11.5px; }
.sf-placeholder span { flex: 1; }
.sf-unavailable { font-size: 11.5px; color: var(--bad-dim); margin-bottom: 6px; }
.sf-actions { display: flex; flex-wrap: wrap; gap: 8px; }
.sf-player { display: none; }
/* The live region stays in the accessibility tree; clipping removes it from
   sight without the display:none that silences a status region. */
.sf-sr-only { position: absolute; width: 1px; height: 1px; margin: -1px;
  padding: 0; overflow: hidden; clip: rect(0 0 0 0); clip-path: inset(50%);
  white-space: nowrap; border: 0; }
.sf-separation-status { font-size: 11.5px; color: var(--muted); margin: 2px 0 6px; }
.sf-gate { display: flex; flex-direction: column; gap: 6px; padding: 12px;
  border: 1px solid var(--line2); border-radius: 10px; background: var(--well);
  margin: 4px 0 10px; }
.sf-gate-title { font-size: 13px; font-weight: 600; }
.sf-model-card { padding: 10px 12px; border: 1px solid var(--line2); border-radius: 10px;
  background: var(--well); font-size: 11.5px; color: var(--text); line-height: 1.45; }
.sf-gate-summary { font-size: 11.5px; color: var(--text); }
.sf-gate-meta { font-size: 10.5px; color: var(--muted); font-family: var(--mono); }
.sf-gate-notice { font-size: 11px; color: var(--warn); line-height: 1.45; }
.sf-stem-badge { font-size: 9px; text-transform: uppercase; letter-spacing: 0.06em;
  color: var(--muted); border: 1px solid var(--line2); border-radius: 999px; padding: 0 6px; }
.sf-level-badge { font-size: 10px; color: var(--dim); letter-spacing: 0.01em; }
.sf-stall { border: 1px solid var(--warn-line); background: var(--warn-bg); border-radius: 10px;
  padding: 10px 12px; display: flex; flex-direction: column; gap: 6px; }
.sf-stall-text { font-size: 11.5px; color: var(--warn); }
.sf-export-modal { width: min(480px, 94vw); display: flex; flex-direction: column;
  gap: 12px; }
.sf-export-body { display: flex; flex-direction: column; gap: 10px; width: 100%; }
.sf-export-title { font-size: 18px; font-weight: 650; letter-spacing: -0.01em; }
.sf-format-list { display: flex; flex-direction: column; gap: 6px; }
.sf-format-row { display: flex; align-items: center; gap: 10px;
  padding: 7px 10px; border: 1px solid var(--line2); border-radius: 9px; cursor: pointer;
  background: var(--well); }
.sf-format-row:hover { border-color: var(--line-hover); }
.sf-format-row:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
.sf-format-row.is-active { border-color: var(--accent-line); background: var(--accent-soft); }
.sf-format-radio { width: 12px; height: 12px; flex: none; border-radius: 50%;
  border: 1px solid var(--line-hover); }
.sf-format-row.is-active .sf-format-radio {
  border-color: var(--accent); background: var(--accent);
  box-shadow: inset 0 0 0 2px var(--accent-deep); }
.sf-format-main { display: flex; flex-direction: column; gap: 1px; min-width: 0; flex: 1; }
.sf-format-name { font-size: 12.5px; font-weight: 550; }
.sf-format-size { font-size: 10.5px; color: var(--muted); }
.sf-export-summary { border-top: 1px solid var(--line); padding-top: 8px;
  display: flex; flex-direction: column; gap: 2px; }
.sf-export-batch-names { display: flex; flex-direction: column; gap: 2px;
  min-width: 0; }
.sf-export-batch-name { color: var(--text); font-size: 12px;
  overflow-wrap: anywhere; }
.sf-export-scope { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.sf-export-section-facts { display: contents; }
.sf-export-normalize { display: flex; flex-direction: column; gap: 2px; }
.sf-mixdown-balance { display: flex; flex-direction: column; gap: 2px; }
.sf-mixdown-row { display: flex; align-items: center; gap: 10px; min-height: 22px; }
.sf-mixdown-stem { flex: 1; min-width: 0; font-size: 12.5px; font-weight: 550; }
.sf-mixdown-db { width: 46px; flex: none; font-size: 10.5px; font-family: var(--mono);
  color: var(--dim); text-align: right; }
.sf-mixdown-state { min-width: 84px; flex: none; font-size: 10.5px; color: var(--muted);
  text-align: right; }
.sf-mixdown-row.is-muted .sf-mixdown-stem,
.sf-mixdown-row.is-muted .sf-mixdown-db { color: var(--muted); }
.sf-imported-action { align-self: flex-start; margin-top: 4px; }
.sf-export-footer { display: flex; justify-content: flex-end; gap: 8px;
  border-top: 1px solid var(--line); padding-top: 10px; }
.sf-export-confirm { font-weight: 600; }
.sf-exportbar { flex: none; display: flex; align-items: center; gap: 10px;
  padding: 7px 16px; background: var(--rail); border-top: 1px solid var(--line); }
.sf-exportbar.is-failure { background: var(--bad-bg); border-top-color: var(--bad-line); }
.sf-exportbar-icon { color: var(--good); }
.sf-exportbar.is-failure .sf-exportbar-icon { color: var(--bad-text); }
.sf-exportbar-main { display: flex; flex-direction: column; gap: 1px;
  min-width: 0; flex: 1; }
.sf-exportbar-title { font-size: 11.5px; font-weight: 600; color: var(--text);
  overflow-wrap: anywhere; }
.sf-exportbar-detail { font-size: 10.5px; color: var(--muted); }
.sf-exportbar-code { font-size: 10.5px; color: var(--bad-dim);
  font-family: var(--mono); }
.sf-exportbar.is-cancelled { background: var(--warn-bg); border-top-color: var(--warn-line); }
.sf-exportbar.is-cancelled .sf-exportbar-icon { color: var(--warn); }
.sf-exportbar-batch { flex-direction: column; align-items: stretch; gap: 6px;
  padding: 8px 16px; }
.sf-exportbar-head { display: flex; align-items: center; gap: 10px; }
.sf-exportbar-items { display: flex; flex-direction: column; gap: 3px;
  padding-left: 26px; }
.sf-exportbar-item { display: flex; align-items: flex-start; gap: 6px; }
.sf-exportbar-item-icon { margin-top: 2px; flex: none; color: var(--dim); }
.sf-exportbar-item-icon.is-good { color: var(--good); }
.sf-exportbar-item-icon.is-bad { color: var(--bad-text); }
.sf-exportbar-item-main { display: flex; flex-direction: column; gap: 1px;
  min-width: 0; }
.sf-exportbar-item-label { font-size: 11px; font-weight: 600; color: var(--text); }
.sf-exportbar-item-detail { font-size: 10.5px; color: var(--muted);
  overflow-wrap: anywhere; }
.sf-export-folder { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.sf-export-folder-path { overflow-wrap: anywhere; }
/* The playhead, played edge, and overlays still update; only the glide between
   states is motion the user asked the OS to remove. Focus rings and Quasar's
   ripple are untouched because they carry feedback, not decoration. */
@media (prefers-reduced-motion: reduce) {
  .sf-waveform-played, .sf-waveform-playhead { transition: none; }
  .q-dialog__inner, .q-dialog__backdrop, .q-menu, .q-tooltip, .q-notification {
    animation: none !important; transition: none !important; }
}
"""
)


@dataclass(slots=True)
class UiContext:
    """Process-wide state the page reads or calls; rebuilt only by a new app launch."""

    service: WorkspaceService
    dialogs: AudioFileDialog
    save_dialog: SaveAudioFileDialog | None = None
    folder_dialog: FolderDialog | None = None
    open_path: PathOpener | None = None
    show_recovery: bool = False
    recovery_dismissed: bool = False
    restore_dismissed: bool = False
    preflight: PreflightView | None = None
    diagnostics: DiagnosticsProvider | None = None
    clipboard: ClipboardWriter | None = None
    on_language_change: Callable[[str], None] | None = None
    resource_warning_dismissed: bool = False
    separation_clock: Callable[[], float] = time.monotonic
    separation_stall_seconds: float = 30.0
    window_title: Callable[[str], None] | None = None

    @property
    def playback_available(self) -> bool:
        """False only for the preflight's degraded preview stack."""
        return self.preflight is None or not self.preflight.degraded


@dataclass(frozen=True, slots=True)
class PitchJobSpec:
    """What one submitted Render asked for, so a finished Job routes by kind."""

    track_id: str
    semitones: int
    scope: RenderScope
    speed_percent: int = NEUTRAL_SPEED_PERCENT


@dataclass(frozen=True, slots=True)
class Notice:
    """One coded inline error card; the raw detail never reaches the UI."""

    failure: JobFailure
    origin: OriginKind | None = None
    retry: Callable[[], str | None] | None = None


class RecentEntry(Protocol):
    """The fields the rail needs from ``settings.RecentFile`` without importing it."""

    @property
    def source_id(self) -> str: ...

    @property
    def title(self) -> str: ...

    @property
    def origin_kind(self) -> OriginKind: ...

    @property
    def last_opened(self) -> datetime: ...


_context: UiContext | None = None
_drop_target: WorkspacePage | None = None
_drop_installed = False


def configure(context: UiContext) -> UiContext:
    """Set the context ``index`` uses; production calls this before ``ui.run``."""
    global _context
    _context = context
    return context


def build_page(context: UiContext) -> WorkspacePage:
    """Build one client's workspace page from the shared context."""
    return WorkspacePage(context)


@ui.page("/")
def index() -> None:
    """Render the root page."""
    if _context is None:
        _render_unconfigured()
        return
    build_page(_context).build()


def _render_unconfigured() -> None:
    ui.page_title(i18n.t("app.name"))
    with ui.column().classes("absolute-center items-center gap-2"):
        ui.label(i18n.t("app.name")).classes("text-3xl font-bold")
        ui.label(i18n.t("app.tagline")).classes("text-base")


class TransportSourceKind(StrEnum):
    """Where one playable source comes from."""

    ROW = "row"
    MIXER = "mixer"


MixerStatusSignature = tuple[MixPreviewStatus, str, str | None]
"""The Mixer fields whose change the page reflects: status, target key, error."""


@dataclass(frozen=True, slots=True)
class MixerSwap:
    """Where a pending ready mix should land when no mix is loaded yet."""

    position_s: float
    playing: bool


@dataclass(frozen=True, slots=True)
class TransportSource:
    """One playable source the page's single player can carry.

    A row source mirrors one Output row's Preview; a Mixer source is a temporary
    mix with no Output row. Only a row source carries a Preview key that the
    service can resolve, so availability must dispatch on the kind.
    """

    kind: TransportSourceKind
    key: str
    url: str
    track_id: str

    @property
    def is_row(self) -> bool:
        """Whether the service can resolve this source as an Output Preview."""
        return self.kind is TransportSourceKind.ROW

    @classmethod
    def for_row(cls, track_id: str, preview: PreviewTarget) -> TransportSource:
        return cls(TransportSourceKind.ROW, preview.key, preview.url, track_id)

    @classmethod
    def for_mixer(cls, track_id: str, key: str, url: str) -> TransportSource:
        return cls(TransportSourceKind.MIXER, key, url, track_id)


class WorkspacePage:
    """The variant A shell for one client."""

    def __init__(self, context: UiContext) -> None:
        self.context = context
        self.service = context.service
        self.dialogs = context.dialogs
        self._selected_id: str | None = None
        self._recent_expanded = False
        self._dialog_busy = False
        self._settings_opener: str | None = None
        self._watched_jobs: set[str] = set()
        self._reported_jobs: set[str] = set()
        self._import_retries: dict[str, Callable[[], str | None]] = {}
        self._job_signature: tuple[str, str, int, str, str] | None = None
        self._job_bar_visible = False
        self._job_announcer = JobAnnouncer()
        self._job_status: ui.label | None = None
        self._notice: Notice | None = None
        self._add_button: ui.button | None = None
        self._add_hint: ui.label | None = None
        self._youtube_action: ui.button | None = None
        self._youtube_dialog: ui.dialog | None = None
        self._youtube_dialog_row: YouTubeRow | None = None
        self._youtube_declined = False
        self._restore_dialog: ui.dialog | None = None
        self._restore_checks: dict[str, ui.checkbox] = {}
        self._restore_confirm: ui.button | None = None
        self._youtube_row: YouTubeRow | None = None
        self._recent_signature: tuple[tuple[str, bool], ...] | None = None
        self._client: Client | None = None
        self._dialog_host: ui.element | None = None
        self._last_busy = False
        self._player: ui.audio | None = None
        self._loaded_track_id: str | None = None
        self._loaded_source: TransportSource | None = None
        self._is_playing = False
        self._position_s = 0.0
        self._elapsed_label: ui.label | None = None
        self._seek_input: ui.element | None = None
        self._seek_max = 0.1
        self._active_key: dict[str, str] = {}
        self._show_all_stems: set[str] = set()
        self._export_jobs: dict[str, ExportSpec] = {}
        self._export_batches: dict[str, ExportBatchSpec] = {}
        self._save_original_jobs: dict[str, SaveOriginalSpec] = {}
        self._mixdown_jobs: dict[str, MixdownSpec] = {}
        self._export_notice: (
            ExportNotice | ExportBatchNotice | SaveOriginalNotice | MixdownNotice | None
        ) = None
        self._export_status = ExportStatusBar()
        self._export_batch_status = ExportBatchStatusBar()
        self._save_original_status = SaveOriginalStatusBar()
        self._folder_dialog: FolderDialog = (
            context.folder_dialog if context.folder_dialog is not None else NativeFolderDialog()
        )
        self._save_dialog: SaveAudioFileDialog = (
            context.save_dialog if context.save_dialog is not None else NativeSaveDialog()
        )
        self._unavailable_previews: set[tuple[str, str]] = set()
        self._mixer_states: dict[str, MixerState] = {}
        self._selected_stem: dict[str, str] = {}
        self._mixer_on: set[str] = set()
        self._mixer_dry_sources: dict[str, TransportSource] = {}
        self._mixer_statuses: dict[str, MixerStatusSignature] = {}
        self._mixer_swaps: dict[str, MixerSwap] = {}
        self._mixer_card = MixerCard()
        self._section_row = SectionRow()
        self._section_strip: ui.element | None = None
        self._section_handles: dict[SectionEdge, ui.element] = {}
        self._section_export_keys: dict[str, tuple[str, str]] = {}
        self._section_play_out_s: float | None = None
        self._section_play_marker: ui.element | None = None
        self._section_stop_signal: ui.element | None = None
        self._shortcut_state: ui.element | None = None
        self._shortcut_signal: ui.element | None = None
        self._shortcuts_dialog: ShortcutsDialog | None = None
        self._pitch = PitchCard(
            self.service,
            on_select=self._select_version,
            on_job_started=self._pitch_job_started,
            on_clear_cache=self._clear_cache,
            diagnostics=context.diagnostics,
            clipboard=context.clipboard,
            open_path=context.open_path,
        )
        self._pitch_jobs: dict[str, PitchJobSpec] = {}
        self._separation = SeparationCard(
            self.service,
            on_job_started=self._separation_job_started,
            on_cancel=self._cancel_active_job,
            on_open_about=self._open_about,
            on_clear_cache=self._clear_cache,
            diagnostics=context.diagnostics,
            clipboard=context.clipboard,
            open_path=context.open_path,
            clock=context.separation_clock,
            stall_seconds=context.separation_stall_seconds,
        )
        self._separation_jobs: dict[str, str] = {}
        self._export_sheet = ExportSheet(
            self.service,
            self._save_dialog,
            self._folder_dialog,
            on_job_started=self._export_job_started,
            on_batch_started=self._export_batch_job_started,
            on_save_original_started=self._save_original_job_started,
            on_mixdown_started=self._mixdown_job_started,
            diagnostics=context.diagnostics,
            clipboard=context.clipboard,
            open_path=context.open_path,
        )

    # -- composition --------------------------------------------------------

    def build(self) -> None:
        self._client = context.client
        self._set_window_title(i18n.t("app.name"))
        ui.add_css(SHELL_CSS)
        ui.add_body_html(f"<script>{WAVEFORM_DRAW_JS}</script>")
        ui.add_body_html(f"<script>{SHORTCUTS_JS}</script>")
        ui.add_body_html(f"<script>{DIALOG_FOCUS_TRAP_JS}</script>")
        ui.add_body_html(f"<script>{FOCUS_PRESERVATION_JS}</script>")
        ui.on("sf_view_state", self._restore_view_state)
        theme.apply().mark("theme-colors")
        ui.dark_mode(True)
        with ui.element("div").classes("sf-shell"):
            self._build_rail()
            with (
                ui.element("main")
                .classes("sf-main")
                .props(aria_label(i18n.t("page.main_aria_label")))
                .mark("main")
            ):
                # One region from the first build: a Job that starts later always
                # has somewhere to speak, and nothing refreshes it away.
                with (
                    ui.element("div")
                    .classes("sf-sr-only")
                    .props("role=status aria-live=polite aria-atomic=true")
                    .mark("job-status-region")
                ):
                    self._job_status = ui.label("").mark("job-status")
                with ui.element("div"):
                    self._banner()
                with ui.element("div").classes("sf-scroll"):
                    with ui.element("div").classes("sf-notice-slot"):
                        self._notice_block()
                    with ui.element("div").classes("sf-detail-slot"):
                        self._detail()
                with ui.element("div").mark("job-slot"):
                    self._job_bar()
                # One element per client for the whole app.
                with ui.element("div").classes("sf-player"):
                    self._player = ui.audio("", controls=False).props("preload=none").mark("player")
                    self._player.on("error", self._on_player_error)
                    self._player.on(
                        "timeupdate",
                        self._on_time_update,
                        throttle=PLAYBACK_CLOCK_THROTTLE_S,
                        js_handler=PLAYBACK_PROGRESS_JS,
                    )
                    self._player.on(
                        "ended",
                        self._on_ended,
                        js_handler="() => emit(true)",
                    )
                    self._player.on(
                        "play",
                        lambda _=None: None,
                        js_handler=SECTION_PLAY_JS,
                    )
                    self._section_play_marker = (
                        ui.element("div")
                        .classes("sf-section-play-marker")
                        .style("display:none")
                        .mark("section-play-marker")
                    )
                    self._section_stop_signal = (
                        ui.element("button")
                        .classes("sf-section-stop-signal")
                        .props("type=button aria-hidden=true tabindex=-1")
                        .style("display:none")
                        .on("click", self._on_section_play_stopped)
                        .mark("section-stop-signal")
                    )
                    self._shortcut_state = (
                        ui.element("div")
                        .classes("sf-shortcut-state")
                        .props(
                            'data-enabled="'
                            + ("true" if self.service.keyboard_shortcuts_enabled() else "false")
                            + '"'
                        )
                        .style("display:none")
                        .mark("shortcut-state")
                    )
                    self._shortcut_signal = (
                        ui.element("button")
                        .classes("sf-shortcut-signal")
                        .props("type=button aria-hidden=true tabindex=-1")
                        .style("display:none")
                        .on(
                            "click",
                            self._on_shortcut_signal,
                            js_handler=("(e) => emit(e.currentTarget.dataset.payload || '{}')"),
                        )
                        .mark("shortcut-signal")
                    )
                # A host outside every refreshable region so Settings or About
                # stays open when a Job finishes and refreshes the rail footer.
                self._dialog_host = ui.element("div").mark("dialog-host")
        # The sheet is one persistent dialog; see ExportSheet.build for why.
        self._export_sheet.build()
        ui.timer(POLL_INTERVAL_S, self.poll)
        self._install_drop_handler()
        self._maybe_open_restore()

    def _build_rail(self) -> None:
        with (
            ui.element("aside")
            .classes("sf-rail")
            .props(aria_label(i18n.t("page.rail_aria_label")))
            .mark("rail")
        ):
            with ui.element("div").classes("sf-brand"):
                mark = theme.image_html(theme.LOGO_SVG, size=28, css_class="sf-brand-mark")
                if mark is not None:
                    ui.html(mark, sanitize=False).mark("brand-mark")
                with ui.element("div"):
                    ui.label(i18n.t("app.name")).classes("sf-brand-name")
                    ui.label(i18n.t("app.brand_subtitle")).classes("sf-brand-sub")
            with ui.element("div").classes("sf-add"):
                self._add_button = (
                    ui.button(
                        i18n.t("page.import_audio"),
                        icon="add",
                        on_click=lambda _=None: self._open_files("import-audio"),
                    )
                    .props("unelevated no-caps " + focus_key("import-audio"))
                    .classes("w-full sf-primary-button")
                    .mark("add-audio")
                )
                self._add_hint = ui.label(
                    i18n.t("page.add_busy_hint") if self._busy() else i18n.t("page.add_hint")
                ).classes("sf-add-hint")
                self._youtube_action = (
                    ui.button(
                        i18n.t("page.youtube_action"),
                        icon="smart_display",
                        on_click=self._open_youtube,
                    )
                    .props("outline no-caps " + focus_key("youtube-action"))
                    .classes("w-full sf-add-secondary")
                    .mark("youtube-action")
                )
                self._youtube_action.set_visibility(self.service.youtube_enabled())
                self._youtube_action.set_enabled(not self._busy())
            with (
                ui.element("nav")
                .classes("sf-tracks")
                .props(aria_label(i18n.t("page.tracks_nav_aria")))
                .mark("tracks")
            ):
                self._tracks()
            with (
                ui.element("nav")
                .classes("sf-recent")
                .props(aria_label(i18n.t("page.recent_nav_aria")))
            ):
                self._recent()
            with ui.element("div").classes("sf-foot"):
                self._footer()

    # -- refreshable regions ------------------------------------------------

    @ui.refreshable_method
    def _tracks(self) -> None:
        snapshot = self.service.snapshot()
        ui.label(i18n.t("page.tracks_heading", count=len(snapshot))).classes("sf-rail-label")
        if not snapshot.tracks:
            ui.label(i18n.t("page.tracks_empty")).classes("sf-rail-empty")
            return
        for track in snapshot.tracks:
            current = track.track_id == self._selected_id
            selected = " is-selected" if current else ""
            row = (
                ui.element("div")
                .classes(f"sf-track{selected}")
                .mark("track", f"track-{track.track_id}")
            )
            status_text, status_class = self._track_status(track)
            with row:
                hit = (
                    ui.element("div")
                    .classes("sf-track-hit")
                    .props(
                        "role=button tabindex=0 "
                        + focus_key(f"track-row-{track.track_id}")
                        + (' aria-current="true"' if current else "")
                    )
                    .mark("track-row", f"track-row-{track.track_id}")
                    .on("click", lambda _=None, item=track: self._select_track(item.track_id))
                    .on(
                        "keydown",
                        button_key_handler(partial(self._select_track, track.track_id)),
                        js_handler=BUTTON_KEYS_JS,
                    )
                )
                with hit:
                    (
                        ui.icon(formatting.track_icon(track.source.origin_kind))
                        .classes("sf-track-ic")
                        .mark("track-icon", f"track-icon-{track.track_id}")
                    )
                    with ui.element("div").classes("sf-track-main"):
                        ui.label(track.title).classes("sf-track-title")
                        (
                            ui.label(self._track_meta(track, status_text))
                            .classes("sf-track-meta")
                            .mark("track-meta", f"track-meta-{track.track_id}")
                        )
                    ui.element("span").classes(f"sf-dot {status_class}").mark(
                        "track-dot", f"track-dot-{track.track_id}"
                    )
                playing = self._loaded_track_id == track.track_id and self._is_playing
                play = (
                    ui.button(
                        icon="pause" if playing else "play_arrow",
                        on_click=lambda _=None, item=track: self._play_from_row(item.track_id),
                        color=None,
                    )
                    .props(
                        "flat dense round size=sm "
                        + aria_label(
                            i18n.t(
                                "page.track_pause_aria" if playing else "page.track_play_aria",
                                title=track.title,
                            )
                        )
                        + " "
                        + focus_key(f"track-play-{track.track_id}")
                    )
                    .mark("track-play", f"track-play-{track.track_id}")
                )
                self._apply_play_enabled(play, available=self._track_has_playable(track))
                (
                    ui.button(
                        icon="close",
                        on_click=lambda _=None, item=track: self._confirm_remove(item),
                        color=None,
                    )
                    .props(
                        "flat dense round size=sm "
                        + aria_label(i18n.t("page.track_remove_aria", title=track.title))
                        + " "
                        + focus_key(f"track-remove-{track.track_id}")
                    )
                    .classes("sf-track-remove")
                    .mark("remove-track")
                )

    @ui.refreshable_method
    def _recent(self) -> None:
        self._recent_signature = self._recent_state()
        entries = self.service.recent_files()
        if not entries:
            return
        youtube_off = not self.service.youtube_enabled()
        ui.label(i18n.t("page.recent_heading")).classes("sf-rail-label")
        visible = entries if self._recent_expanded else entries[:RECENT_VISIBLE]
        for entry in visible:
            available = self.service.recent_available(entry.source_id)
            missing = "" if available else " is-missing"
            blocked = youtube_off and entry.origin_kind is OriginKind.YOUTUBE
            off = " is-off" if blocked else ""
            row = (
                ui.element("div")
                .classes(f"sf-recent-row{missing}{off}")
                .mark("recent", f"recent-{entry.source_id}")
            )
            with row:
                hit = (
                    ui.element("div")
                    .classes(f"sf-recent-hit{' is-disabled' if blocked else ''}")
                    .mark("recent-row")
                )
                if not blocked:
                    hit.props(
                        "role=button tabindex=0 " + focus_key(f"recent-row-{entry.source_id}")
                    )
                    hit.on(
                        "click",
                        lambda _=None, item=entry: self._open_recent(item),
                    )
                    hit.on(
                        "keydown",
                        button_key_handler(partial(self._open_recent, entry)),
                        js_handler=BUTTON_KEYS_JS,
                    )
                with hit:
                    ui.icon("movie" if entry.origin_kind is OriginKind.YOUTUBE else "description")
                    ui.label(entry.title).classes("sf-recent-title")
                    if blocked:
                        ui.label(i18n.t("page.youtube_off")).classes("sf-recent-meta").mark(
                            f"recent-meta-{entry.source_id}"
                        )
                    else:
                        ui.label(
                            formatting.format_relative_time(entry.last_opened)
                            if available
                            else i18n.t("page.recent_missing_retry")
                        ).classes("sf-recent-meta").mark(f"recent-meta-{entry.source_id}")
                if not available:
                    (
                        ui.button(
                            icon="close",
                            on_click=lambda _=None, item=entry: self._remove_recent(item),
                            color=None,
                        )
                        .props(
                            "flat dense round size=xs "
                            + aria_label(i18n.t("page.recent_forget_aria", title=entry.title))
                            + " "
                            + focus_key(f"recent-forget-{entry.source_id}")
                        )
                        .mark("forget-recent")
                    )
        if len(entries) > RECENT_VISIBLE:
            ui.button(
                i18n.t("page.recent_show_less")
                if self._recent_expanded
                else i18n.t("page.recent_show_more"),
                on_click=self._toggle_recent,
                color=None,
            ).props("flat dense no-caps size=sm " + focus_key("recent-toggle")).classes(
                "sf-fineprint"
            )

    @ui.refreshable_method
    def _footer(self) -> None:
        used = self.service.cache_usage_bytes()
        cap = self.service.cache_cap_bytes()
        percent = formatting.cache_percent(used, cap)
        with ui.element("div").classes("sf-cache-line"):
            ui.label(i18n.t("page.cache_label"))
            ui.label(
                i18n.t(
                    "page.cache_usage",
                    used=formatting.format_bytes(used),
                    cap=formatting.format_bytes(cap),
                )
            )
        bar = (
            ui.element("div")
            .classes("sf-bar")
            .props(
                f"role=progressbar aria-valuemin=0 aria-valuemax=100 aria-valuenow={percent} "
                + aria_label(i18n.t("page.cache_usage_aria"))
            )
        )
        with bar:
            ui.element("i").style(f"width:{percent}%")
        with ui.element("div").classes("sf-foot-line"):
            with ui.row().classes("items-center gap-2"):
                entry = (
                    ui.button(icon="keyboard", on_click=self._open_shortcuts, color=None)
                    .props("flat dense round")
                    .classes("sf-control sf-control--icon")
                    .props(aria_label(i18n.t("shortcut.title")) + " " + focus_key("open-shortcuts"))
                    .mark("open-shortcuts")
                )
                if self.service.keyboard_shortcuts_enabled():
                    apply_hint(entry, SHOW_SHORTCUTS, enabled=True)
                else:
                    entry.tooltip(i18n.t("shortcut.title"))
                (
                    ui.button(
                        i18n.t("settings.title"),
                        on_click=lambda _=None: self._open_settings("open-settings"),
                        color=None,
                    )
                    .props("flat dense no-caps size=sm " + focus_key("open-settings"))
                    .classes("sf-fineprint")
                    .mark("open-settings")
                )
                (
                    ui.button(i18n.t("about.title"), on_click=self._open_about, color=None)
                    .props("flat dense no-caps size=sm " + focus_key("open-about"))
                    .classes("sf-fineprint")
                    .mark("open-about")
                )
            ui.label(i18n.t("page.version_prefix", version=__version__)).classes("sf-fineprint")

    @ui.refreshable_method
    def _banner(self) -> None:
        """At most two banners stack, degraded first."""
        banners: list[str] = []
        if not self.context.playback_available:
            banners.append("degraded")
        if self._resource_warning() is not None and not self.context.resource_warning_dismissed:
            banners.append("resource")
        if self.context.show_recovery and not self.context.recovery_dismissed:
            banners.append("recovery")
        for kind in banners[:2]:
            if kind == "degraded":
                copy = formatting.copy_for(errors.PREFLIGHT_PREVIEW_UNAVAILABLE)
                with (
                    ui.element("div")
                    .classes("sf-banner sf-banner-degraded")
                    .mark("playback-banner")
                ):
                    ui.icon("volume_off")
                    with ui.element("div").classes("sf-banner-text flex-1"):
                        ui.label(copy.headline).classes("sf-banner-headline")
                        ui.label(copy.action).classes("sf-banner-hint")
            elif kind == "resource":
                warning = self._resource_warning()
                assert warning is not None
                with ui.element("div").classes("sf-banner").mark("resource-banner"):
                    ui.icon("memory")
                    ui.label(warning).classes("flex-1")
                    (
                        ui.button(
                            i18n.t("page.resource_warning_dismiss"),
                            on_click=self._dismiss_resource_warning,
                            color=None,
                        )
                        .props("flat dense no-caps size=sm " + focus_key("resource-dismiss"))
                        .mark("resource-dismiss")
                    )
            else:
                with ui.element("div").classes("sf-banner").mark("recovery-banner"):
                    ui.icon("info")
                    ui.label(i18n.t("page.recovery_headline")).classes("flex-1")
                    ui.button(
                        i18n.t("page.recovery_dismiss"),
                        on_click=self._dismiss_recovery,
                        color=None,
                    ).props("flat dense no-caps size=sm " + focus_key("recovery-dismiss"))

    def _resource_warning(self) -> str | None:
        report = self.context.preflight
        if report is None:
            return None
        for check in report.checks:
            if check.name == "resources" and check.status == "warn":
                return check.message
        return None

    def _dismiss_resource_warning(self) -> None:
        self.context.resource_warning_dismissed = True
        self._banner.refresh()

    @ui.refreshable_method
    def _notice_block(self) -> None:
        if self._notice is None:
            return
        notice = self._notice
        failure = notice.failure
        copy = formatting.copy_for(
            failure.code,
            formatting.reason_from_detail(failure.detail),
            context=failure.context,
            origin=notice.origin,
        )
        with ui.element("div").classes("sf-notice").mark("import-error"):
            ui.label(copy.headline).classes("sf-notice-headline")
            ui.label(copy.action).classes("sf-notice-action")
            error_details(
                code=failure.code,
                marker="import-details",
                job_id=failure.job_id,
                log_path=failure.log_path,
                diagnostics=self.context.diagnostics,
                clipboard=self.context.clipboard,
                open_path=self.context.open_path,
            )
            if notice.retry is not None:
                retry = (
                    ui.button(
                        i18n.t("common.retry"),
                        on_click=self._retry_import,
                    )
                    .props("unelevated no-caps size=sm " + focus_key("import-retry"))
                    .mark("import-retry")
                )
                retry.set_enabled(not self._busy())
            if failure.code in {errors.STORAGE_DISK_FULL, errors.STORAGE_CACHE_FULL}:
                clear = (
                    ui.button(
                        i18n.t("settings.cache.clear"),
                        on_click=self._clear_cache,
                        color=None,
                    )
                    .props("flat dense no-caps size=sm " + focus_key("notice-clear-cache"))
                    .mark("notice-clear-cache")
                )
                clear.set_enabled(not self._busy())

    @ui.refreshable_method
    def _detail(self) -> None:
        track = self._selected_track()
        if track is None:
            self._empty_state()
            return
        self._youtube_row = None
        meta = formatting.detail_meta(track)
        with ui.element("div").classes("sf-detail").mark("track-detail"):
            with ui.element("div").classes("sf-head"):
                with ui.element("div"):
                    heading(track.title, level=1, css_class="sf-title")
                    (ui.label(" · ".join(meta)).classes("sf-detail-meta").mark("detail-meta"))
                    level_adjusted = formatting.level_adjusted_label(track.gain_db)
                    if level_adjusted is not None:
                        ui.label(level_adjusted).classes("sf-level-badge").mark("level-adjusted")
                    if track.source.downmixed:
                        ui.label(i18n.t("page.downmix_note")).classes("sf-fineprint").mark(
                            "downmix-note"
                        )
                with ui.element("div").classes("sf-head-actions"):
                    (
                        ui.button(
                            icon="settings",
                            on_click=lambda _=None: self._open_settings("detail-settings"),
                            color=None,
                        )
                        .props(
                            "flat dense round size=sm "
                            + aria_label(i18n.t("page.open_settings_aria"))
                            + " "
                            + focus_key("detail-settings")
                        )
                        .mark("detail-settings")
                        .tooltip(i18n.t("settings.title"))
                    )
                    (
                        ui.button(
                            icon="delete",
                            on_click=lambda _=None, item=track: self._confirm_remove(item),
                            color=None,
                        )
                        .props(
                            "flat dense round size=sm "
                            + aria_label(i18n.t("page.track_remove_aria", title=track.title))
                            + " "
                            + focus_key("detail-remove")
                        )
                        .mark("detail-remove")
                        .tooltip(i18n.t("page.remove_track_tooltip"))
                    )
            view = self._effective_view(track)
            self._signal_path(track, view)
            self._transport(track, view)
            self._mixer(track, view)
            with ui.element("div").classes("sf-two-up"):
                self._pitch_card(track, view.active.key)
                self._separation_card(track)
            self._outputs(track, view)

    def _empty_state(self) -> None:
        busy = self._busy()
        disabled = " is-disabled" if busy else ""
        youtube_on = self.service.youtube_enabled()
        lede = i18n.t("page.empty_lede_youtube") if youtube_on else i18n.t("page.empty_lede")
        with (
            ui.element("div").classes("sf-empty").mark("empty-state"),
            ui.element("div").classes("sf-empty-card"),
        ):
            heading(
                i18n.t("page.empty_title"),
                level=1,
                css_class="sf-empty-title",
            )
            ui.label(lede).classes("sf-lede")
            dropzone = (
                ui.element("div")
                .classes(f"sf-dropzone{disabled}")
                .props(
                    aria_label(i18n.t("page.import_audio"))
                    + " "
                    + focus_key("dropzone")
                    + (" tabindex=-1 aria-disabled=true" if busy else " role=button tabindex=0")
                )
                .mark("dropzone")
                .on("click", lambda _=None: self._open_files("dropzone"))
                .on(
                    "keydown",
                    button_key_handler(lambda: self._open_files("dropzone")),
                    js_handler=BUTTON_KEYS_JS,
                )
            )
            with dropzone:
                ui.icon("upload_file").classes("text-3xl sf-drop-icon")
                ui.label(i18n.t("page.drop_title")).classes("sf-drop-title")
                ui.label(i18n.t("page.drop_subtitle")).classes("sf-drop-sub")
            if youtube_on:
                ui.label(i18n.t("page.or")).classes("sf-or")
                self._youtube_row = self._make_youtube_row(busy=busy)
                self._youtube_row.build()
            else:
                self._youtube_row = None
            # Informational only; the download gate stays in the
            # Separation card where the action is invoked.
            models = self.service.separation_models()
            preferred = self.service.preferred_separation_model()
            model = next(item for item in models if item.name == preferred)
            if not model.installed:
                ui.label(
                    i18n.t(
                        "page.model_card",
                        model=formatting.separation_model_label(model),
                        size=formatting.model_size(model.total_size_bytes),
                    )
                ).classes("sf-model-card").mark("empty-model-card")

    # -- Output versions and rows ------------------------------------------

    def _requested_version(self, track_id: str) -> str:
        return self._active_key.get(track_id, "original")

    def _remember_version(self, track_id: str, key: str) -> None:
        """Make one Track's effective version its page selection and record value."""
        self._active_key[track_id] = key
        self.service.remember_output_version(track_id, key)

    def _effective_view(
        self,
        track: Track,
        requested: str | None = None,
    ) -> TrackOutputView:
        """The requested view, writing a fallback back into the selection."""
        view = self.service.track_outputs(
            track,
            self._requested_version(track.track_id) if requested is None else requested,
        )
        if view.fell_back:
            self._remember_version(track.track_id, view.active.key)
        return view

    def _badges_for(self, row: OutputRowView, version: OutputVersion) -> tuple[str, ...]:
        if row.key == "original":
            return (i18n.t("page.badge_source"),)
        pair: list[str] = []
        if version.semitones != 0:
            pair.append(formatting.format_semitones(version.semitones))
        if version.speed_percent != NEUTRAL_SPEED_PERCENT:
            pair.append(formatting.format_speed(version.speed_percent))
        if row.key == "master":
            return tuple(pair)
        badges: list[str] = []
        if row.primary:
            badges.append(i18n.t("page.badge_primary"))
        if row.role == INSTRUMENTAL_ROLE:
            badges.append(i18n.t("page.badge_sum"))
        if row.role in ALL_STEM_ROLES and not row.primary:
            badges.append(i18n.t("page.badge_stem"))
        badges.extend(pair)
        return tuple(badges)

    def _pitch_card(self, track: Track, active_key: str) -> None:
        self._pitch.build(track, active_key=active_key, busy=self._busy())

    def _separation_card(self, track: Track) -> None:
        self._separation.build(track, busy=self._busy())

    def _mixer_roles(self, track: Track, view: TrackOutputView) -> tuple[str, ...]:
        """The active version's Stem roles in presentation order, no Instrumental.

        Output rows already carry the version's Stem set; a master Render has a
        single ``master``/``original`` row and therefore no Mixer. A set whose
        master is gone keeps its recorded roles so the card can name the repair.
        """
        version = view.active
        if version.scope is not None and version.scope is not RenderScope.STEMS:
            return ()
        roles = mixer_roles(row.role for row in version.outputs)
        if roles:
            return roles
        return self.service.mix_preview_version_roles(track, version.key)

    def _mixer_state(self, track_id: str, roles: Sequence[str]) -> MixerState:
        state = self._mixer_states.get(track_id)
        if state is None:
            state = MixerState.neutral(roles)
            self._mixer_states[track_id] = state
        return state

    def _selected_stem_role(self, track_id: str, roles: Sequence[str]) -> str | None:
        """The M/S target, defaulting to the first Stem and following role changes.

        The selection is page state rather than the card's, because a detail
        refresh rebuilds the card after every toggle and transport action. A
        version change keeps a role that still exists and falls back to the
        first Stem otherwise.
        """
        if not roles:
            return None
        current = self._selected_stem.get(track_id)
        if current not in roles:
            current = roles[0]
            self._selected_stem[track_id] = current
        return current

    def _select_stem(self, track_id: str, role: str) -> None:
        """Adopt a Mixer row as the M/S target without rebuilding the card."""
        if self._selected_stem.get(track_id) == role:
            return
        self._selected_stem[track_id] = role
        self._mixer_card.set_selected(role)

    def _mixer(self, track: Track, view: TrackOutputView) -> None:
        """The Mixer card, editable even when Preview playback is degraded.

        The controls shape a Mixdown as well as Preview, so a missing player
        must not take the only Mixdown entry point with it. The transport keeps
        the source toggle out of degraded mode and no render starts here.
        """
        roles = self._mixer_roles(track, view)
        if not roles:
            return
        selected_role = self._selected_stem_role(track.track_id, roles)
        shortcuts_on = self.service.keyboard_shortcuts_enabled()
        available = self.service.mix_preview_version_available(track, view.active.key)
        mixdown_enabled = (
            available
            and self.service.mixdown_available(track, view.active.key)
            and self._active_separation_job(track.track_id) is None
            and not self._export_sheet.saving
        )
        source_on = track.track_id in self._mixer_on and available
        target = self.service.mix_preview_target(track.track_id)
        repair_label, repair_action, on_repair = self._mixer_repair(track, view)
        state = self._mixer_state(track.track_id, roles)
        clipping = self._mixer_clipping(track, view, state)
        self._mixer_card.build(
            track,
            roles=roles,
            state=state,
            source_on=source_on,
            on_gain=lambda role, gain_db: self._set_mixer_gain(track, view, role, gain_db),
            on_reset=lambda: self._reset_mixer(track, view),
            on_export_mixdown=lambda: self._open_mixdown_export(track, view),
            mixdown_enabled=mixdown_enabled,
            on_retry=lambda: self._retry_mixer(track, view),
            updating=(source_on and target.status == "rendering" and bool(target.url)),
            error_code=target.error_code if target.status == "failed" else None,
            unavailable=not available,
            on_mute=lambda role, muted: self._set_mixer_mute(track, view, role, muted),
            on_solo=lambda role, soloed: self._set_mixer_solo(track, view, role, soloed),
            clipping=clipping,
            repair_label=repair_label if not available else None,
            repair_action=repair_action if not available else None,
            on_repair=on_repair if not available else None,
            selected_role=selected_role,
            on_select_stem=lambda role: self._select_stem(track.track_id, role),
            shortcuts_enabled=shortcuts_on,
        )

    def _mixer_repair(
        self,
        track: Track,
        view: TrackOutputView,
    ) -> tuple[str, str, Callable[[], None]]:
        """The existing repair for the active version's kind, naming its Artifact."""
        if view.active.scope is not None:
            return (
                i18n.t("page.outputs_repair_render"),
                i18n.t("page.outputs_repair_render_action"),
                lambda: self._rerender(track, view.active),
            )
        return (
            i18n.t("page.outputs_repair_separate"),
            i18n.t("page.outputs_repair_separate_action"),
            lambda: self._separation.request_separation(track),
        )

    def _set_mixer_gain(
        self,
        track: Track,
        view: TrackOutputView,
        role: str,
        gain_db: float,
    ) -> None:
        """Store one row's gain, re-render while on, and re-guard the badge."""
        state = self._mixer_state(track.track_id, self._mixer_roles(track, view))
        channel = replace(state.channel(role), gain_db=gain_db)
        self._mixer_states[track.track_id] = state.with_channel(role, channel)
        self._rerender_mixer(track, view)
        self._sync_mixer_clipping(track, view)

    def _set_mixer_mute(
        self,
        track: Track,
        view: TrackOutputView,
        role: str,
        muted: bool,
    ) -> None:
        """Apply one row's Mute; muting clears Solo so the two never coexist."""
        self._set_mixer_toggle(track, view, role, muted=muted)

    def _set_mixer_solo(
        self,
        track: Track,
        view: TrackOutputView,
        role: str,
        soloed: bool,
    ) -> None:
        """Apply one row's Solo; soloing clears Mute so the two never coexist."""
        self._set_mixer_toggle(track, view, role, soloed=soloed)

    def _set_mixer_toggle(
        self,
        track: Track,
        view: TrackOutputView,
        role: str,
        *,
        muted: bool | None = None,
        soloed: bool | None = None,
    ) -> None:
        """Write one Mute or Solo, clearing the other so the pair stays exclusive."""
        state = self._mixer_state(track.track_id, self._mixer_roles(track, view))
        channel = state.channel(role)
        if muted is not None:
            channel = (
                replace(channel, muted=True, soloed=False)
                if muted
                else replace(channel, muted=False)
            )
        if soloed is not None:
            channel = (
                replace(channel, soloed=True, muted=False)
                if soloed
                else replace(channel, soloed=False)
            )
        self._mixer_states[track.track_id] = state.with_channel(role, channel)
        self._rerender_mixer(track, view)
        self._detail.refresh()

    def _reset_mixer(self, track: Track, view: TrackOutputView) -> None:
        """Return every channel to neutral, keeping the Mixer source as it was.

        The detail rebuild carries the neutral state into every slider and the
        badge; a card-local refresh would replay the arguments of its last
        build, which are the shaped values this reset replaces.
        """
        roles = self._mixer_roles(track, view)
        if not roles:
            return
        self._mixer_states[track.track_id] = self._mixer_state(track.track_id, roles).reset(roles)
        self._rerender_mixer(track, view)
        self._detail.refresh()

    def _mixer_clipping(
        self,
        track: Track,
        view: TrackOutputView,
        state: MixerState,
    ) -> bool:
        """Whether this balance's measured peak is above full scale.

        The read answers ``None`` unless the measurement was made for exactly
        this input set and balance, so a pending, failed, or superseded render
        never borrows its peak for the warning.
        """
        peak = self.service.mix_preview_clip_peak(track, view.active.key, state)
        return peak is not None and peak > 0.0

    def _sync_mixer_clipping(self, track: Track, view: TrackOutputView) -> None:
        """Keep the Clipping badge tied to the balance the card now shows.

        A slider emits one change per step, so rebuilding the card here would
        drop the control under the pointer; only the badge and the card class
        change, and they change even while the Mixer source is off, when no
        render would otherwise refresh the card.
        """
        roles = self._mixer_roles(track, view)
        state = self._mixer_state(track.track_id, roles)
        self._mixer_card.set_clipping(self._mixer_clipping(track, view, state))

    def _rerender_mixer(self, track: Track, view: TrackOutputView) -> None:
        if track.track_id not in self._mixer_on:
            return
        if not self.service.mix_preview_version_available(track, view.active.key):
            self._mixer_off(track)
            return
        state = self._mixer_states[track.track_id]
        self.service.request_mix_preview(track, view.active.key, state)

    def _retry_mixer(self, track: Track, view: TrackOutputView) -> None:
        """Re-request the current state and version after a coded failure."""
        self._rerender_mixer(track, view)
        self._detail.refresh()

    def _mixer_source(self, track_id: str) -> TransportSource | None:
        target = self.service.mix_preview_target(track_id)
        if not target.url:
            return None
        return TransportSource.for_mixer(track_id, target.key, target.url)

    def _waveform_key(
        self,
        track: Track,
        current: OutputRowView | None,
        mixer_on: bool,
    ) -> str | None:
        """The dry row whose envelope the strip draws, including under the Mixer.

        The Mixer's temporary file has no envelope, so its source keeps the dry
        row's strip visible and dimmed rather than blanking the transport.
        """
        if mixer_on:
            dry = self._mixer_dry_sources.get(track.track_id)
            if dry is not None:
                return dry.key
        if current is None or current.preview is None:
            return None
        return current.preview.key

    # -- Section ------------------------------------------------------------

    def _section_duration_samples(self, duration_s: float) -> int:
        return max(1, round(duration_s * SECTION_SAMPLE_RATE))

    def _fitted_section(
        self,
        track: Track,
        version_key: str,
        duration_s: float,
    ) -> SectionView | None:
        """Fit the stored Section to this version, clearing one that cannot keep the minimum.

        The read is the only place the stored pair is normalised, so the row and
        handles always see boundaries the version can actually play and export.
        """
        view = self.service.section(track.track_id, version_key)
        if view is None:
            return None
        duration_samples = self._section_duration_samples(duration_s)
        clamped = clamp_section(
            Section(view.start_sample, view.end_sample),
            duration_samples,
        )
        if clamped is None:
            self.service.clear_section(track.track_id)
            return None
        if (clamped.start_sample, clamped.end_sample) != (view.start_sample, view.end_sample):
            return self.service.set_section(track.track_id, version_key, clamped)
        return view

    def _fitted_section_value(
        self,
        track: Track,
        version_key: str,
        duration_s: float,
    ) -> Section | None:
        view = self._fitted_section(track, version_key, duration_s)
        if view is None:
            return None
        return Section(view.start_sample, view.end_sample)

    def _store_section(
        self,
        track: Track,
        version_key: str,
        duration_s: float,
        section: Section | None,
    ) -> None:
        if section is None:
            self.service.clear_section(track.track_id)
            view = None
        else:
            view = self.service.set_section(track.track_id, version_key, section)
        if self._section_play_out_s is not None:
            self._set_section_play_out(view.end_s if view is not None else None)
        self._show_section(view, duration_s)

    def _show_section(self, view: SectionView | None, duration_s: float) -> None:
        """Reflect a Section on the existing row and handles without a transport rebuild."""
        self._section_row.set_section(view)
        self._refresh_section_waveform(view, duration_s)

    def _refresh_section_waveform(
        self,
        section: SectionView | None,
        duration_s: float,
    ) -> None:
        duration_samples = self._section_duration_samples(duration_s)
        start = section.start_sample if section is not None else 0
        end = section.end_sample if section is not None else duration_samples
        strip = self._section_strip
        if strip is not None:
            strip.style(
                f"--sf-section-in: {start / duration_samples:.6f}; "
                f"--sf-section-out: {end / duration_samples:.6f}"
            )
            if section is None:
                strip.classes(add="is-unset")
            else:
                strip.classes(remove="is-unset")
        for edge, sample in ((SectionEdge.IN, start), (SectionEdge.OUT, end)):
            handle = self._section_handles.get(edge)
            if handle is None:
                continue
            minimum, maximum, text, ghost = self._section_handle_metrics(
                edge, duration_samples, section
            )
            handle.style(f"left: {sample / duration_samples * 100:.6f}%")
            handle.props(
                self._section_slider_aria(
                    minimum=minimum,
                    maximum=maximum,
                    sample=sample,
                    text=text,
                )
            )
            if ghost:
                handle.classes(add="is-ghost")
            else:
                handle.classes(remove="is-ghost")

    @staticmethod
    def _section_handle_metrics(
        edge: SectionEdge,
        duration_samples: int,
        section: SectionView | None,
    ) -> tuple[int, int, str, bool]:
        if section is None:
            return 0, duration_samples, i18n.t("page.section_unset"), True
        if edge is SectionEdge.IN:
            return (
                0,
                section.end_sample - SECTION_MIN_SAMPLES,
                formatting.format_section_time(section.start_s),
                False,
            )
        return (
            section.start_sample + SECTION_MIN_SAMPLES,
            duration_samples,
            formatting.format_section_time(section.end_s),
            False,
        )

    @staticmethod
    def _section_slider_aria(*, minimum: int, maximum: int, sample: int, text: str) -> str:
        """The four slider attributes both Section handles and their refresh share."""
        return (
            f"aria-valuemin={round(minimum / SECTION_SAMPLE_RATE * 1000)} "
            f"aria-valuemax={round(maximum / SECTION_SAMPLE_RATE * 1000)} "
            f"aria-valuenow={round(sample / SECTION_SAMPLE_RATE * 1000)} "
            f'aria-valuetext="{text}"'
        )

    def _commit_section_text(
        self,
        track: Track,
        version_key: str,
        duration_s: float,
        edge: SectionEdge,
        text: str,
    ) -> None:
        """Commit one typed boundary; unreadable text restores the last valid Section."""
        duration_samples = self._section_duration_samples(duration_s)
        current = self._fitted_section_value(track, version_key, duration_s)
        placed = section_from_text(current, edge, text, duration_samples)
        if placed is None:
            # Empty or unreadable text is not a request to delete; Clear owns that.
            self._show_section(
                self._fitted_section(track, version_key, duration_s),
                duration_s,
            )
            return
        self._store_section(track, version_key, duration_s, placed)

    def _step_section(
        self,
        track: Track,
        version_key: str,
        duration_s: float,
        edge: SectionEdge,
        key: str,
        shift: bool,
        text: str,
    ) -> None:
        """Move one boundary from its typed draft or committed value."""
        duration_samples = self._section_duration_samples(duration_s)
        current = self._fitted_section_value(track, version_key, duration_s)
        base = current
        if text.strip():
            typed = section_from_text(current, edge, text, duration_samples)
            if typed is None:
                self._show_section(
                    self._fitted_section(track, version_key, duration_s),
                    duration_s,
                )
                return
            base = typed
        if key == "Home":
            placed = place_section_point(base, edge, 0, duration_samples)
        elif key == "End":
            placed = place_section_point(base, edge, duration_samples, duration_samples)
        else:
            delta = self._section_delta(key, shift)
            if delta is None:
                return
            placed = nudge_section_point(base, edge, delta, duration_samples)
        self._store_section(track, version_key, duration_s, placed)

    def _commit_section_drag(
        self,
        track: Track,
        version_key: str,
        duration_s: float,
        edge: SectionEdge,
        args: object,
    ) -> None:
        """Commit the client's snapped release position once, not every pointermove."""
        sample = self._section_drag_sample(args)
        if sample is None:
            return
        duration_samples = self._section_duration_samples(duration_s)
        current = self._fitted_section_value(track, version_key, duration_s)
        placed = place_section_point(
            current,
            edge,
            sample,
            duration_samples,
            snap_samples=SECTION_DRAG_SAMPLES,
        )
        self._store_section(track, version_key, duration_s, placed)

    @staticmethod
    def _section_drag_sample(args: object) -> int | None:
        if isinstance(args, dict):
            args = args.get("sample")
        if isinstance(args, bool) or not isinstance(args, (int, float)):
            return None
        value = float(args)
        if not math.isfinite(value):
            return None
        return round(value)

    @staticmethod
    def _section_delta(key: str, shift: bool) -> int | None:
        if key in {"ArrowRight", "ArrowUp"}:
            direction = 1
        elif key in {"ArrowLeft", "ArrowDown"}:
            direction = -1
        else:
            return None
        return direction * (SECTION_SHIFT_ARROW_SAMPLES if shift else SECTION_ARROW_SAMPLES)

    def _clear_section(self, track: Track, duration_s: float) -> None:
        self._clear_section_play()
        self.service.clear_section(track.track_id)
        self._section_row.cancel_edit()
        self._show_section(None, duration_s)

    def _section_bounds(self, track: Track) -> tuple[float, float] | None:
        """The active version's fitted Section in canonical seconds."""
        view = self._effective_view(track)
        duration = duration_or(view.active.duration_s, track.duration_s) or 0.0
        section = self._fitted_section(track, view.active.key, duration)
        if section is None:
            return None
        return section.start_s, section.end_s

    def _playback_start(self, track: Track, *, same: bool) -> tuple[bool, float]:
        """Resume inside a Section, otherwise start at In and arm the Out stop."""
        bounds = self._section_bounds(track)
        if bounds is None:
            self._clear_section_play()
            return same, 0.0
        start, end = bounds
        resume = same and start <= self._position_s < end
        position = self._position_s if resume else start
        self._set_section_play_out(end)
        return resume, position

    def _set_section_play_out(self, out_s: float | None) -> None:
        """Arm or clear the client's one-shot stop without rebuilding the player."""
        self._section_play_out_s = out_s
        if self._section_play_marker is None:
            return
        if out_s is None:
            self._section_play_marker.props(remove="data-out")
        else:
            self._section_play_marker.props(f'data-out="{out_s:.6f}"')

    def _clear_section_play(self) -> None:
        self._set_section_play_out(None)

    def _on_section_play_stopped(self) -> None:
        """Adopt the client's Out stop, which the animation-frame guard just made."""
        out = self._section_play_out_s
        if out is None:
            return
        self._clear_section_play()
        self._is_playing = False
        self._position_s = out
        self._refresh_playback()

    def _section_export_target_key(self, track: Track, version_key: str) -> str | None:
        """Resolve the selected dry output when the action is clicked, not when built."""
        view = self._effective_view(track, version_key)
        mixer_on = track.track_id in self._mixer_on
        return self._section_export_key(track, view.active.key, view.active.outputs, mixer_on)

    def _remember_section_export(self, track_id: str, row: OutputRowView) -> None:
        """Keep the row the user played, even after its preview stops resolving."""
        if row.export_key is None:
            return
        self._section_export_keys[track_id] = (
            self._active_key.get(track_id, "original"),
            row.export_key,
        )

    def _section_export_key(
        self,
        track: Track,
        version_key: str,
        rows: Sequence[OutputRowView],
        mixer_on: bool,
    ) -> str | None:
        """The selected dry output's export key, never the Mixer preview.

        The Mixer plays a temporary sum with no export target, so its source
        only names which dry row the user selected. A row whose preview is gone
        still keeps its committed export target, so the key remembered when the
        row was played outranks the version's first exportable row. A remembered
        key from another version is stale and falls through.
        """
        remembered = self._section_export_keys.get(track.track_id)
        if remembered is not None:
            remembered_version, export_key = remembered
            if remembered_version == version_key and any(
                row.export_key == export_key for row in rows
            ):
                return export_key
        source = self._loaded_source
        if self._loaded_track_id == track.track_id and source is not None and source.is_row:
            match = next(
                (row for row in rows if row.preview is not None and row.preview.key == source.key),
                None,
            )
            if match is not None and match.export_key is not None:
                return match.export_key
        if mixer_on:
            dry = self._mixer_dry_sources.get(track.track_id)
            if dry is not None:
                match = next(
                    (row for row in rows if row.preview is not None and row.preview.key == dry.key),
                    None,
                )
                if match is not None and match.export_key is not None:
                    return match.export_key
        return next((row.export_key for row in rows if row.export_key is not None), None)

    def _open_section_export(
        self,
        track: Track,
        *,
        export_key: str | None,
        version_key: str,
        duration_s: float,
    ) -> None:
        if self._busy() or export_key is None or self._section_row.editing is not None:
            return
        section = self._fitted_section_value(track, version_key, duration_s)
        if section is None:
            return
        self._export_sheet.open_section(
            track,
            target_key=export_key,
            version_key=version_key,
            section=section,
            options=ExportOpenOptions(opener="section-export"),
        )

    def _mixer_source_active(self, track: Track, view: TrackOutputView) -> bool:
        """Whether the Mixer owns this version's transport source."""
        mixer_available = bool(self._mixer_roles(track, view)) and (
            self.service.mix_preview_version_available(track, view.active.key)
        )
        return track.track_id in self._mixer_on and mixer_available

    def _transport_playable(self, track: Track, view: TrackOutputView) -> bool:
        """Whether the visible Play control and Space may start this source."""
        if not self._playback_allowed():
            return False
        if self._mixer_source_active(track, view):
            return self._mixer_source(track.track_id) is not None
        current = self._current_row(track, view.active.outputs)
        return (
            current is not None
            and current.preview is not None
            and not self._preview_unavailable(track.track_id, current.preview)
        )

    def _seek_ready(self, track: Track, view: TrackOutputView) -> bool:
        """Whether the visible seek range and the arrow keys may move the clock."""
        if not self._playback_allowed():
            return False
        if self._mixer_source_active(track, view):
            return self._mixer_source(track.track_id) is not None
        return self._current_row(track, view.active.outputs) is not None

    def _transport(self, track: Track, view: TrackOutputView) -> None:
        rows = view.active.outputs
        current = self._current_row(track, rows)
        playing = self._loaded_track_id == track.track_id and self._is_playing
        duration = duration_or(view.active.duration_s, track.duration_s) or 0.0
        position = self._position_s if self._loaded_track_id == track.track_id else 0.0
        slider_max = duration if duration > 0 else 0.1
        self._seek_max = slider_max
        latest = view.latest
        ab_version = view.ab_version
        ab_reason = (
            i18n.t("page.ab_needs_100_speed") if latest is not None and ab_version is None else None
        )
        active_key = view.active.key
        shortcuts_on = self.service.keyboard_shortcuts_enabled()
        version_label = formatting.label_text(view.active.label)
        mixer_roles = self._mixer_roles(track, view)
        mixer_available = bool(mixer_roles) and self.service.mix_preview_version_available(
            track, view.active.key
        )
        mixer_on = self._mixer_source_active(track, view)
        mixer_source = self._mixer_source(track.track_id) if mixer_on else None
        mixer_target = self.service.mix_preview_target(track.track_id) if mixer_on else None
        waveform_key = self._waveform_key(track, current, mixer_on)
        waveform = self.service.waveform(track, waveform_key) if waveform_key else None
        duration_samples = self._section_duration_samples(duration)
        section = self._fitted_section(track, view.active.key, duration)
        section_export_key = self._section_export_key(
            track,
            view.active.key,
            rows,
            mixer_on,
        )
        section_in = section.start_sample if section is not None else 0
        section_out = section.end_sample if section is not None else duration_samples
        section_in_ratio = section_in / duration_samples
        section_out_ratio = section_out / duration_samples
        progress = 0.0 if duration <= 0 else min(1.0, max(0.0, position / duration))
        strip_classes = "sf-waveform"
        if mixer_on:
            strip_classes += " is-mix"
        if waveform is None:
            strip_classes += " is-placeholder"
        if section is None:
            strip_classes += " is-unset"
        unavailable = self._preview_unavailable(
            track.track_id, current.preview if current is not None else None
        )
        playable = self._transport_playable(track, view)
        if mixer_on:
            # A first render has no source yet; naming it as the mix would make
            # an empty player look ready to play.
            if mixer_source is not None or (
                mixer_target is not None and mixer_target.status == "rendering"
            ):
                now_text = i18n.t(
                    "page.now_playing_version",
                    name=i18n.t("page.mixer_title"),
                    version=version_label,
                )
            else:
                now_text = i18n.t("page.transport_preview_unavailable")
        elif current is None or unavailable:
            now_text = i18n.t("page.transport_preview_unavailable")
        else:
            now_text = formatting.label_text(current.label)
            if active_key != "original":
                now_text = i18n.t("page.now_playing_version", name=now_text, version=version_label)
        with (
            ui.element("section")
            .classes("sf-transport")
            .props(aria_label(i18n.t("page.transport_aria_label")))
            .mark("transport")
        ):
            play = (
                ui.button(
                    icon="pause" if playing else "play_arrow",
                    on_click=lambda _=None: self._toggle_transport(track.track_id),
                )
                .props(
                    "unelevated round "
                    + aria_label(i18n.t("page.pause_aria" if playing else "page.play_aria"))
                    + " "
                    + focus_key("transport-play")
                )
                .classes("sf-play-lg")
                .mark("transport-play")
            )
            self._apply_play_enabled(play, available=playable)
            apply_hint(
                play,
                PLAY_PAUSE,
                enabled=shortcuts_on and playable and self._playback_allowed(),
            )
            with ui.element("div").classes("sf-transport-main"):
                with ui.element("div").classes("sf-transport-line"):
                    ui.label(now_text).classes("sf-now-title").mark("now-playing")
                    with ui.element("div").classes("sf-transport-time"):
                        self._elapsed_label = (
                            ui.label(formatting.format_duration(position))
                            .classes("sf-time-part")
                            .mark("elapsed")
                        )
                        (
                            ui.label(
                                i18n.t(
                                    "page.transport_duration",
                                    duration=formatting.format_duration(duration),
                                )
                            )
                            .classes("sf-time-part")
                            .mark("transport-duration")
                        )
                strip = (
                    ui.element("div")
                    .classes(strip_classes)
                    .props(f'data-duration="{duration:.6f}" data-samples="{duration_samples}"')
                    .style(
                        f"--sf-waveform-progress: {progress:.6f}; "
                        f"--sf-section-in: {section_in_ratio:.6f}; "
                        f"--sf-section-out: {section_out_ratio:.6f}"
                    )
                    .mark("waveform")
                )
                self._section_strip = strip
                self._section_handles = {}
                if waveform is not None:
                    peaks = json.dumps(_waveform_amplitudes(waveform), separators=(",", ":"))
                    strip.props(f'data-peaks="{peaks}"')
                with strip:
                    if waveform is None:
                        (
                            ui.html(_waveform_placeholder_markup(), sanitize=False, tag="svg")
                            .classes("sf-waveform-svg")
                            .props(
                                f'viewBox="0 0 {WAVEFORM_VIEW_WIDTH:g} {WAVEFORM_HEIGHT:g}" '
                                'preserveAspectRatio="none" aria-hidden="true" focusable="false"'
                            )
                            .mark("waveform-svg")
                        )
                    else:
                        (
                            ui.element("canvas")
                            .classes("sf-waveform-canvas")
                            .props('aria-hidden="true"')
                            .mark("waveform-canvas")
                        )
                        (
                            ui.element("canvas")
                            .classes("sf-waveform-canvas sf-waveform-played")
                            .props('aria-hidden="true"')
                            .mark("waveform-canvas")
                        )
                    (
                        ui.element("div")
                        .classes("sf-waveform-section")
                        .props('aria-hidden="true"')
                        .mark("waveform-section")
                    )
                    (
                        ui.element("div")
                        .classes("sf-waveform-playhead")
                        .props('aria-hidden="true"')
                        .mark("waveform-playhead")
                    )
                    seek = (
                        ui.element("input")
                        .props(
                            f"type=range min=0 max={slider_max} step=0.1 "
                            f"value={min(max(position, 0.0), slider_max)} "
                            f"{aria_label(i18n.t('page.playback_position_aria_label'))} "
                            f"{focus_key('seek')} "
                            f'aria-valuetext="{formatting.format_duration(position)}"'
                        )
                        .classes("sf-waveform-hit")
                        .mark("seek")
                    )
                    seek.on("input", self._seek, js_handler=SEEK_PROGRESS_JS)
                    seek_ready = self._seek_ready(track, view)
                    apply_hint(
                        seek,
                        (SEEK, SEEK_FINE),
                        enabled=shortcuts_on and seek_ready,
                    )
                    if not seek_ready:
                        seek.props("disabled")
                    self._seek_input = seek
                    self._section_handle(
                        track,
                        view.active.key,
                        duration,
                        duration_samples,
                        SectionEdge.IN,
                        section_in,
                        section_in_ratio,
                        section,
                    )
                    self._section_handle(
                        track,
                        view.active.key,
                        duration,
                        duration_samples,
                        SectionEdge.OUT,
                        section_out,
                        section_out_ratio,
                        section,
                    )
                if ab_reason is not None:
                    (
                        ui.label(ab_reason)
                        .classes("sf-fineprint")
                        .props(f"id={AB_REASON_ID}")
                        .mark("ab-reason")
                    )
                self._section_row.build(
                    track.track_id,
                    view.active.key,
                    section=section,
                    on_commit=lambda edge, text: self._commit_section_text(
                        track, view.active.key, duration, edge, text
                    ),
                    on_step=lambda edge, key, shift, text: self._step_section(
                        track, view.active.key, duration, edge, key, shift, text
                    ),
                    on_clear=lambda: self._clear_section(track, duration),
                    on_export=lambda: self._open_section_export(
                        track,
                        export_key=self._section_export_target_key(track, view.active.key),
                        version_key=view.active.key,
                        duration_s=duration,
                    ),
                    can_export=not self._busy() and section_export_key is not None,
                )
            with ui.element("div").classes("sf-transport-right"):
                with (
                    ui.element("div")
                    .classes("sf-ab")
                    .props(f"role=group {aria_label(i18n.t('page.ab_label'))}")
                ):
                    ui.label(i18n.t("page.ab_label")).classes("sf-ab-label").mark("ab-label")
                    original = (
                        ui.button(
                            i18n.t("common.original"),
                            on_click=lambda _=None: self._select_ab(track, "original"),
                            color=None,
                        )
                        .props(
                            "flat dense no-caps "
                            + pressed(active_key == "original")
                            + " "
                            + focus_key("ab-original")
                        )
                        .classes("sf-control" + (" is-active" if active_key == "original" else ""))
                        .mark("ab-original")
                    )
                    original_enabled = self._playback_allowed()
                    original.set_enabled(original_enabled)
                    apply_hint(
                        original,
                        AB_ORIGINAL,
                        enabled=shortcuts_on and original_enabled,
                    )
                    ab = (
                        ui.button(
                            formatting.label_text(ab_version.label)
                            if ab_version is not None
                            else i18n.t("page.ab_render_fallback"),
                            on_click=lambda _=None: self._select_ab(track, "render"),
                            color=None,
                        )
                        .props(
                            "flat dense no-caps "
                            + pressed(ab_version is not None and active_key == ab_version.key)
                            + " "
                            + focus_key("ab-render")
                        )
                        # B names one stable set, the newest Render at 100% Speed;
                        # any other active Render leaves neither side lit rather
                        # than mislabelling the active set.
                        .classes(
                            "sf-control"
                            + (
                                " is-active"
                                if ab_version is not None and active_key == ab_version.key
                                else ""
                            )
                        )
                        .mark("ab-preview", "ab-latest")
                    )
                    if ab_reason is not None:
                        ab.props(f"aria-describedby={AB_REASON_ID}")
                    ab_enabled = ab_version is not None and self._playback_allowed()
                    ab.set_enabled(ab_enabled)
                    apply_hint(ab, AB_RENDER, enabled=shortcuts_on and ab_enabled)
                if mixer_roles and self._playback_allowed():
                    toggle_label = (
                        i18n.t("page.mixer_toggle")
                        if mixer_available
                        else i18n.t("page.mixer_unavailable")
                    )
                    toggle = (
                        ui.button(
                            i18n.t("page.mixer_toggle"),
                            on_click=lambda _=None: self._toggle_mixer(track, view),
                            color=None,
                        )
                        .props(
                            "flat dense no-caps "
                            + aria_label(toggle_label)
                            + " "
                            + pressed(mixer_on)
                            + " "
                            + focus_key("mixer-toggle")
                        )
                        .classes(
                            "sf-control sf-mixer-toggle"
                            + (" is-active" if mixer_on else "")
                            + ("" if mixer_available else " is-unavailable")
                        )
                        .mark("mixer-toggle")
                    )
                    toggle.set_enabled(mixer_available)
                    if not mixer_available:
                        toggle.tooltip(toggle_label)
                export_key = current.export_key if current is not None else None
                export = (
                    ui.button(
                        i18n.t("common.export"),
                        icon="file_download",
                        on_click=lambda _=None: self._open_export(
                            track, export_key=export_key, opener="export-action"
                        ),
                        color=None,
                    )
                    .props("flat dense no-caps " + focus_key("export-action"))
                    .classes("sf-control")
                    .mark("export-action")
                )
                export.set_enabled(not self._busy() and export_key is not None)

    def _section_handle(
        self,
        track: Track,
        version_key: str,
        duration_s: float,
        duration_samples: int,
        edge: SectionEdge,
        sample: int,
        ratio: float,
        section: SectionView | None,
    ) -> None:
        """One Waveform handle: pointer drag, arrow keys, Home/End, and slider ARIA."""
        minimum, maximum, text, ghost = self._section_handle_metrics(
            edge, duration_samples, section
        )
        classes = "sf-waveform-handle is-ghost" if ghost else "sf-waveform-handle"
        label = i18n.t(
            "page.section_in_handle_aria_label"
            if edge is SectionEdge.IN
            else "page.section_out_handle_aria_label"
        )
        aria = self._section_slider_aria(
            minimum=minimum,
            maximum=maximum,
            sample=sample,
            text=text,
        )
        handle = (
            ui.element("button")
            .props(
                f"type=button role=slider aria-orientation=horizontal {aria_label(label)} "
                f"{aria} data-edge={edge.value} {focus_key(f'section-handle-{edge.value}')}"
            )
            .classes(classes + f" is-{edge.value}")
            .style(f"left: {ratio * 100:.6f}%")
            .mark(f"waveform-handle-{edge.value}")
        )
        self._section_handles[edge] = handle
        handle.on(
            "pointerdown",
            lambda event, item=edge: self._commit_section_drag(
                track, version_key, duration_s, item, event.args
            ),
            js_handler=SECTION_DRAG_JS,
        )
        handle.on(
            "keydown",
            lambda event, item=edge: self._section_handle_key(
                track, version_key, duration_s, item, event.args
            ),
            js_handler=(
                "(e) => { if (['ArrowLeft','ArrowRight','ArrowUp','ArrowDown',"
                "'Home','End'].includes(e.key)) { e.preventDefault(); "
                "emit({key: e.key, shift: e.shiftKey}); } }"
            ),
        )

    def _section_handle_key(
        self,
        track: Track,
        version_key: str,
        duration_s: float,
        edge: SectionEdge,
        args: object,
    ) -> None:
        if not isinstance(args, dict):
            return
        key = args.get("key")
        if not isinstance(key, str):
            return
        self._step_section(
            track,
            version_key,
            duration_s,
            edge,
            key,
            bool(args.get("shift")),
            "",
        )

    def _visible_output_rows(self, track: Track, view: TrackOutputView) -> list[OutputRowView]:
        """The Output rows the card shows, in the order the digits name them."""
        expanded = track.track_id in self._show_all_stems
        return [
            row
            for row in view.active.outputs
            if row.key in ("original", "master") or expanded or row.primary
        ]

    def _outputs(self, track: Track, view: TrackOutputView) -> None:
        rows = view.active.outputs
        with ui.element("section").classes("sf-card").mark("outputs"):
            with ui.element("div").classes("sf-card-head"):
                heading(i18n.t("page.outputs_title"), level=2, css_class="sf-card-title")
                with ui.element("div").classes("sf-actions"):
                    if len(view.versions) > 1:
                        self._version_tabs(track, view)
                    batch_targets = self.service.export_batch_targets(track, view.active.key)
                    export_all = (
                        ui.button(
                            i18n.t("page.outputs_export_all"),
                            icon="file_download",
                            on_click=lambda _=None: self._open_export_batch(
                                track,
                                version_key=view.active.key,
                                opener="outputs-export-all",
                            ),
                            color=None,
                        )
                        .props("flat dense no-caps " + focus_key("outputs-export-all"))
                        .classes("sf-control")
                        .mark("outputs-export-all")
                    )
                    export_all.set_enabled(not self._busy() and len(batch_targets) >= 2)
            if not rows or all(row.preview is None for row in rows):
                ui.label(i18n.t("page.outputs_unavailable")).classes("sf-unavailable").mark(
                    "preview-unavailable"
                )
                error_details(
                    code=errors.PLAYBACK_UNAVAILABLE,
                    marker="playback-error",
                    diagnostics=self.context.diagnostics,
                    clipboard=self.context.clipboard,
                    open_path=self.context.open_path,
                )
            for index, row in enumerate(self._visible_output_rows(track, view), start=1):
                self._output_row(track, row, view.active, index=index)
            secondary_count = sum(
                1 for row in rows if row.key not in ("original", "master") and not row.primary
            )
            if secondary_count:
                if track.track_id in self._show_all_stems:
                    (
                        ui.button(
                            i18n.t("page.outputs_show_less"),
                            on_click=lambda _=None: self._toggle_stems(track),
                            color=None,
                        )
                        .props(
                            "flat dense no-caps size=sm aria-expanded=true "
                            + focus_key("outputs-stem-toggle")
                        )
                        .classes("sf-fineprint")
                        .mark("outputs-show-less")
                    )
                else:
                    (
                        ui.button(
                            i18n.t("page.outputs_show_more", count=secondary_count),
                            icon="expand_more",
                            on_click=lambda _=None: self._toggle_stems(track),
                            color=None,
                        )
                        .props(
                            "flat dense no-caps size=sm aria-expanded=false "
                            + focus_key("outputs-stem-toggle")
                        )
                        .classes("sf-fineprint")
                        .mark("outputs-show-more")
                    )
            elif view.active.key == "original" and not view.has_separation:
                self._outputs_placeholder(track, running=self._separation_running(track))

    def _version_tabs(self, track: Track, view: TrackOutputView) -> None:
        with (
            ui.element("div")
            .classes("sf-tabs")
            .props(f"role=group {aria_label(i18n.t('page.version_tabs_aria'))}")
            .mark("output-tabs")
        ):
            original = view.versions[0]
            (
                ui.button(
                    formatting.label_text(original.label),
                    on_click=lambda _=None: self._select_version(track.track_id, original.key),
                    color=None,
                )
                .props(
                    "flat dense no-caps "
                    + pressed(view.active.key == original.key)
                    + " "
                    + focus_key("output-tab-original")
                )
                .classes(
                    "sf-version-tab sf-control"
                    + (" is-active" if view.active.key == original.key else "")
                )
                .mark("output-tab", "output-tab-original")
            )
            for version in view.versions[1:]:
                classes = "sf-version-tab sf-control"
                if version.key == view.active.key:
                    classes += " is-active"
                if version.stale:
                    classes += " is-stale"
                label = formatting.label_text(version.label)
                text = i18n.t("page.version_tab_stale", label=label) if version.stale else label
                (
                    ui.button(
                        text,
                        on_click=lambda _=None, key=version.key: self._select_version(
                            track.track_id, key
                        ),
                        color=None,
                    )
                    .props(
                        "flat dense no-caps "
                        + pressed(version.key == view.active.key)
                        + " "
                        + focus_key(f"output-tab-{version.key}")
                    )
                    .classes(classes)
                    .mark("output-tab", f"output-tab-{version.key}")
                )

    def _preview_unavailable(self, track_id: str, preview: PreviewTarget | None) -> bool:
        """Whether the browser already failed to load this artifact."""
        return preview is not None and (track_id, preview.key) in self._unavailable_previews

    def _output_row(
        self,
        track: Track,
        row: OutputRowView,
        version: OutputVersion,
        *,
        index: int,
    ) -> None:
        source = self._loaded_source
        playing = (
            self._loaded_track_id == track.track_id
            and source is not None
            and source.is_row
            and row.preview is not None
            and source.key == row.preview.key
            and self._is_playing
        )
        unavailable = row.preview is None or self._preview_unavailable(track.track_id, row.preview)
        shortcuts_on = self.service.keyboard_shortcuts_enabled()
        classes = "sf-output-row"
        if playing:
            classes += " is-playing"
        if unavailable:
            classes += " is-unavailable"
        with ui.element("div").classes(classes).mark("output-row", f"output-row-{row.key}"):
            output_name = formatting.label_text(row.label)
            play = (
                ui.button(
                    icon="pause" if playing else "play_arrow",
                    on_click=lambda _=None, item=row: self._toggle_row(track, item),
                    color=None,
                )
                .props(
                    "flat dense round "
                    + aria_label(
                        i18n.t(
                            "page.output_pause_aria" if playing else "page.output_play_aria",
                            output=output_name,
                        )
                    )
                    + " "
                    + focus_key(f"output-play-{row.key}")
                )
                .classes("sf-control sf-control--icon")
                .mark("output-play", f"output-play-{row.key}")
            )
            reason = self._apply_play_enabled(
                play, available=not unavailable, attach_tooltip=not shortcuts_on
            )
            apply_hint(
                play,
                PLAY_OUTPUT,
                enabled=shortcuts_on,
                keys=str(index),
                aria=str(index),
                reason=reason,
            )
            with ui.element("div").classes("sf-output-main"):
                ui.label(formatting.label_text(row.label)).classes("sf-output-name").mark(
                    "output-label", f"output-label-{row.key}"
                )
                badges = self._badges_for(row, version)
                if badges:
                    with ui.element("div").classes("sf-output-badges"):
                        for badge in badges:
                            ui.label(badge).classes("sf-stem-badge").mark(
                                "output-badge", f"output-badge-{row.key}"
                            )
                        if row.preview is not None and (
                            level_adjusted := formatting.level_adjusted_label(row.preview.gain_db)
                        ):
                            ui.label(level_adjusted).classes("sf-level-badge").mark(
                                "output-level-adjusted", f"output-level-{row.key}"
                            )
                if unavailable:
                    self._repair_action(track, row, version)
            row_duration = duration_or(version.duration_s, track.duration_s)
            (
                ui.label(formatting.format_duration(row_duration))
                .classes("sf-output-duration")
                .mark("output-duration", f"output-duration-{row.key}")
            )
            export = (
                ui.button(
                    icon="file_download",
                    on_click=lambda _=None, item=row: self._open_export(
                        track,
                        export_key=item.export_key,
                        opener=f"output-export-{item.key}",
                    ),
                    color=None,
                )
                .props(
                    "flat dense round "
                    + aria_label(i18n.t("page.output_export_aria", output=output_name))
                    + " "
                    + focus_key(f"output-export-{row.key}")
                )
                .classes("sf-control sf-control--icon")
                .mark("output-export", f"output-export-{row.key}")
            )
            export.set_enabled(not self._busy() and row.export_key is not None)
            export.tooltip(i18n.t("page.outputs_export_tooltip"))

    def _repair_action(self, track: Track, row: OutputRowView, version: OutputVersion) -> None:
        """An unavailable row names the repair for its kind."""
        with (
            ui.element("div")
            .classes("sf-output-repair")
            .mark("output-repair", f"output-repair-{row.key}")
        ):
            if version.scope is not None:
                ui.label(i18n.t("page.outputs_repair_render"))
                button = (
                    ui.button(
                        i18n.t("page.outputs_repair_render_action"),
                        on_click=lambda _=None: self._rerender(track, version),
                        color=None,
                    )
                    .props("flat dense no-caps size=sm " + focus_key(f"output-repair-{row.key}"))
                    .mark("output-repair-render")
                )
            elif row.key == "original":
                ui.label(i18n.t("page.outputs_repair_import"))
                button = (
                    ui.button(
                        i18n.t("page.outputs_repair_import_action"),
                        on_click=lambda _=None, item=row: self._open_files(
                            f"output-repair-{item.key}"
                        ),
                        color=None,
                    )
                    .props("flat dense no-caps size=sm " + focus_key(f"output-repair-{row.key}"))
                    .mark("output-repair-import")
                )
            else:
                ui.label(i18n.t("page.outputs_repair_separate"))
                button = (
                    ui.button(
                        i18n.t("page.outputs_repair_separate_action"),
                        on_click=lambda _=None: self._separation.request_separation(track),
                        color=None,
                    )
                    .props("flat dense no-caps size=sm " + focus_key(f"output-repair-{row.key}"))
                    .mark("output-repair-separate")
                )
            button.set_enabled(not self._busy())

    def _rerender(self, track: Track, version: OutputVersion) -> None:
        if version.scope is None or self._busy():
            return
        try:
            job_id = self.service.render_pitch(
                track,
                version.semitones,
                version.scope,
                speed_percent=version.speed_percent,
            )
        except StemForgeError as error:
            self._pitch.record_failure(
                track.track_id,
                JobFailure.from_error(error),
                version.semitones,
                version.scope,
                version.speed_percent,
            )
            return
        except ValueError:
            return
        self._pitch_job_started(
            job_id,
            track.track_id,
            version.semitones,
            version.scope,
            version.speed_percent,
        )

    def _outputs_placeholder(self, track: Track, *, running: bool) -> None:
        with ui.element("div").classes("sf-placeholder").mark("outputs-placeholder"):
            ui.icon("graphic_eq")
            ui.label(
                i18n.t("page.outputs_placeholder_running")
                if running
                else i18n.t("page.outputs_placeholder")
            )
            if not running:
                button = (
                    ui.button(
                        i18n.t("page.outputs_separate"),
                        on_click=lambda _=None: self._separation.request_separation(track),
                        color=None,
                    )
                    .props("flat dense no-caps size=sm " + focus_key("outputs-separate"))
                    .mark("outputs-separate")
                )
                button.set_enabled(not self._busy())

    def _current_row(self, track: Track, rows: Sequence[OutputRowView]) -> OutputRowView | None:
        source = self._loaded_source
        if self._loaded_track_id == track.track_id and source is not None and source.is_row:
            match = next(
                (row for row in rows if row.preview is not None and row.preview.key == source.key),
                None,
            )
            if match is not None:
                return match
        return next((row for row in rows if row.preview is not None), None)

    def _select_ab(self, track: Track, choice: str) -> None:
        # A/B is a dry comparison: it always turns the Mixer source off while
        # keeping every per-Track gain so the next enable restores the shape.
        self._stop_mixer_for(track.track_id)
        # A/B is a version comparison, so a Section set under the departing side
        # must not silently carry into the comparison.
        self.service.clear_section(track.track_id)
        if choice == "original":
            self._select_version(track.track_id, "original")
            return
        view = self._effective_view(track)
        ab_version = view.ab_version
        self._select_version(
            track.track_id,
            ab_version.key if ab_version is not None else "original",
        )

    def _on_shortcut_signal(self, event: events.GenericEventArguments) -> None:
        """Adopt one validated dispatch from the document listener."""
        dispatch = ShortcutDispatch.from_payload(event.args)
        if dispatch is not None:
            self._dispatch_shortcut(dispatch)

    def _dispatch_shortcut(self, dispatch: ShortcutDispatch) -> None:
        """Run a shortcut through the same page methods the visible control calls."""
        if not self.service.keyboard_shortcuts_enabled():
            return
        # The open dialog owns the window, except its own help key and Escape.
        dialog = self._shortcuts_dialog
        if (
            dialog is not None
            and dialog.is_open
            and dispatch.action not in {SHOW_SHORTCUTS, CLOSE_SHORTCUTS}
        ):
            return
        if dispatch.action == SHOW_SHORTCUTS:
            self._toggle_shortcuts()
            return
        if dispatch.action == CLOSE_SHORTCUTS:
            self._close_shortcuts()
            return
        track = self._selected_track()
        if dispatch.action == AB_ORIGINAL:
            self._dispatch_ab(track, AB_ORIGINAL)
            return
        if dispatch.action == AB_RENDER:
            self._dispatch_ab(track, AB_RENDER)
            return
        if dispatch.action in {MUTE, SOLO}:
            self._dispatch_mixer(track, dispatch.action)
            return
        if track is None or not self._playback_allowed():
            return
        if dispatch.action == PLAY_OUTPUT:
            self._dispatch_output(track, dispatch)
            return
        if dispatch.action == PLAY_PAUSE:
            view = self._effective_view(track)
            if self._transport_playable(track, view):
                self._toggle_transport(track.track_id)
            return
        if dispatch.action in {SEEK, SEEK_FINE}:
            view = self._effective_view(track)
            if self._seek_ready(track, view):
                self._dispatch_seek(track, dispatch)

    def _dispatch_output(self, track: Track, dispatch: ShortcutDispatch) -> None:
        """A digit names one visible row; the Output already loaded is left alone."""
        index = dispatch.output_index
        if index is None:
            return
        rows = self._visible_output_rows(track, self._effective_view(track))
        if index < 1 or index > len(rows):
            return
        row = rows[index - 1]
        preview = row.preview
        if preview is None or self._preview_unavailable(track.track_id, preview):
            return
        if self._loaded_row_is(track.track_id, preview):
            return
        self._toggle_row(track, row)

    def _dispatch_mixer(self, track: Track | None, action: str) -> None:
        """Toggle the Selected Stem's Mute or Solo through the card's own methods.

        The Mixer card stays editable while Preview is degraded, so M and S must
        not be gated on playback. With the source off the methods still write
        the stored state and skip the render.
        """
        if track is None:
            return
        view = self._effective_view(track)
        roles = self._mixer_roles(track, view)
        role = self._selected_stem_role(track.track_id, roles)
        if role is None:
            return
        channel = self._mixer_state(track.track_id, roles).channel(role)
        if action == MUTE:
            self._set_mixer_mute(track, view, role, not channel.muted)
        elif action == SOLO:
            self._set_mixer_solo(track, view, role, not channel.soloed)

    def _dispatch_ab(self, track: Track | None, action: str) -> None:
        """The active side is a no-op; the visible buttons keep their old behaviour."""
        if track is None or not self._playback_allowed():
            return
        view = self._effective_view(track)
        side = "original" if action == AB_ORIGINAL else "render"
        if side == "original":
            if view.active.key == "original":
                return
        else:
            ab_version = view.ab_version
            if ab_version is None or view.active.key == ab_version.key:
                return
        self._select_ab(track, side)

    def _dispatch_seek(self, track: Track, dispatch: ShortcutDispatch) -> None:
        """Seek from the browser's media clock and clamp to the active duration."""
        position = dispatch.position_s
        delta = dispatch.delta_s
        if position is None or delta is None:
            return
        view = self._effective_view(track)
        duration = duration_or(view.active.duration_s, track.duration_s) or 0.0
        if duration <= 0.0:
            return
        target = min(max(position + delta, 0.0), duration)
        self._position_s = target
        player = self._player
        if player is not None and self._player_on_track(track.track_id):
            player.seek(target)
        if self._elapsed_label is not None:
            self._elapsed_label.set_text(formatting.format_duration(target))
        if self._seek_input is not None:
            self._seek_input.props(f"value={min(target, self._seek_max)}")

    def _select_version(self, track_id: str, key: str) -> None:
        """Switch one Track's active version; position never carries over."""
        track = next(
            (item for item in self.service.snapshot().tracks if item.track_id == track_id),
            None,
        )
        if track is None:
            return
        self._clear_section_play()
        mixer_on = track_id in self._mixer_on
        was_playing = self._is_playing
        view = self._effective_view(track, key)
        if not view.fell_back:
            self._remember_version(track_id, view.active.key)
        roles = self._mixer_roles(track, view)
        if roles:
            self._selected_stem_role(track_id, roles)
        manages_player = self._loaded_track_id == track_id or (
            self._loaded_track_id is None and self._selected_id == track_id
        )
        if manages_player:
            rows = view.active.outputs
            source = self._loaded_source
            still_present = (
                source is not None
                and source.is_row
                and any(row.preview is not None and row.preview.key == source.key for row in rows)
            )
            if not still_present:
                if self._player is not None:
                    self._player.pause()
                self._is_playing = False
                self._position_s = 0.0
                first = next((row for row in rows if row.preview is not None), None)
                self._loaded_source = (
                    TransportSource.for_row(track_id, first.preview)
                    if first is not None and first.preview is not None
                    else None
                )
                if (
                    self._loaded_source is not None
                    and self._player is not None
                    and self._playback_allowed()
                ):
                    self._player.set_source(self._loaded_source.url)
                    self._player.seek(0.0)
        if mixer_on:
            if roles and track_id == self._selected_id:
                if self.service.mix_preview_version_available(track, view.active.key):
                    state = self._mixer_state(track_id, roles)
                    self._mixer_swaps[track_id] = MixerSwap(0.0, was_playing)
                    self.service.request_mix_preview(track, view.active.key, state)
                else:
                    self._stop_mixer_for(track_id)
            elif not roles:
                # A version without Stems hides the Mixer; the per-Track gains
                # stay in the state for the next stem-bearing version.
                self._stop_mixer_for(track_id)
        self._refresh_playback()

    def _toggle_stems(self, track: Track) -> None:
        if track.track_id in self._show_all_stems:
            self._show_all_stems.discard(track.track_id)
        else:
            self._show_all_stems.add(track.track_id)
        self._detail.refresh()

    # -- preview player -----------------------------------------------------

    def _play_from_row(self, track_id: str) -> None:
        track = next(
            (item for item in self.service.snapshot().tracks if item.track_id == track_id),
            None,
        )
        if track is None:
            return
        view = self._effective_view(track)
        row = next((item for item in view.active.outputs if item.preview is not None), None)
        if row is not None:
            self._toggle_row(track, row)

    def _toggle_transport(self, track_id: str) -> None:
        track = next(
            (item for item in self.service.snapshot().tracks if item.track_id == track_id),
            None,
        )
        if track is None:
            return
        if track_id in self._mixer_on:
            view = self._effective_view(track)
            if not self.service.mix_preview_version_available(track, view.active.key):
                self._mixer_off(track)
                return
            source = self._mixer_source(track_id)
            if source is not None:
                self._toggle_source(source)
            # The Mixer is the source; never fall through to a dry row while it
            # is on but has no playable file yet.
            return
        view = self._effective_view(track)
        row = self._current_row(track, view.active.outputs)
        if row is not None:
            self._toggle_row(track, row)

    def _toggle_source(self, source: TransportSource) -> None:
        same = self._loaded_track_id == source.track_id and self._loaded_source == source
        if same and self._is_playing:
            self._pause()
            return
        track = next(
            (item for item in self.service.snapshot().tracks if item.track_id == source.track_id),
            None,
        )
        if track is None:
            self._clear_section_play()
            resume, position = same, 0.0
        else:
            resume, position = self._playback_start(track, same=same)
        self._start_source(source, resume=resume, position=position)

    def _toggle_mixer(self, track: Track, view: TrackOutputView) -> None:
        """Turn the Mixer source on (request, then poll) or off (return to dry)."""
        if not self._playback_allowed():
            return
        if track.track_id in self._mixer_on:
            self._mixer_off(track)
            return
        roles = self._mixer_roles(track, view)
        if not roles:
            return
        if not self.service.mix_preview_version_available(track, view.active.key):
            self._detail.refresh()
            return
        state = self._mixer_state(track.track_id, roles)
        source = self._loaded_source
        if source is not None and source.is_row and source.track_id == track.track_id:
            self._mixer_dry_sources[track.track_id] = source
            dry_row = next(
                (
                    row
                    for row in view.active.outputs
                    if row.preview is not None and row.preview.key == source.key
                ),
                None,
            )
            if dry_row is not None:
                self._remember_section_export(track.track_id, dry_row)
            self._mixer_swaps[track.track_id] = MixerSwap(self._position_s, self._is_playing)
        else:
            # Enabling the source is a request to play it from the top.
            self._mixer_swaps[track.track_id] = MixerSwap(0.0, True)
        self.service.request_mix_preview(track, view.active.key, state)
        self._mixer_on.add(track.track_id)
        self._poll_mixer()
        self._refresh_playback()

    def _mixer_off(self, track: Track) -> None:
        """Stop and delete the mix, then restore the dry row and its clock."""
        source = self._loaded_source
        was_mixer = (
            self._loaded_track_id == track.track_id and source is not None and not source.is_row
        )
        playing = self._is_playing
        position = self._position_s
        self.service.stop_mix_preview(track.track_id)
        self._mixer_on.discard(track.track_id)
        self._mixer_statuses.pop(track.track_id, None)
        self._mixer_swaps.pop(track.track_id, None)
        if not was_mixer:
            self._refresh_playback()
            return
        view = self._effective_view(track)
        dry = self._mixer_dry_sources.pop(track.track_id, None)
        row = next(
            (
                item
                for item in view.active.outputs
                if dry is not None and item.preview is not None and item.preview.key == dry.key
            ),
            None,
        )
        if row is None:
            row = self._current_row(track, view.active.outputs)
        if row is None or row.preview is None:
            if self._player is not None:
                self._player.pause()
                self._player.set_source("")
            self._is_playing = False
            self._position_s = 0.0
            self._loaded_source = None
            self._refresh_playback()
            return
        self._loaded_track_id = track.track_id
        self._loaded_source = TransportSource.for_row(track.track_id, row.preview)
        self._position_s = position
        self._is_playing = playing
        if self._player is not None:
            self._player.pause()
            self._player.set_source(row.preview.url)
            self._player.seek(position)
            if playing:
                self._player.play()
        self._refresh_playback()

    def _stop_mixer_for(self, track_id: str) -> None:
        """Turn the Mixer source off, keeping the per-Track gains for the next enable.

        A/B and a version without Stems use this: the temporary file is deleted
        and the player leaves the Mixer source, but the state survives so the
        next toggle restores it.
        """
        self._mixer_statuses.pop(track_id, None)
        self._mixer_swaps.pop(track_id, None)
        if track_id not in self._mixer_on and track_id not in self._mixer_states:
            return
        self.service.stop_mix_preview(track_id)
        self._mixer_on.discard(track_id)
        self._mixer_dry_sources.pop(track_id, None)
        self._leave_mixer_source(track_id)

    def _suspend_mixer_for(self, track_id: str) -> None:
        """Leave a Track's temporary mix on a Track switch but keep its intent.

        The temp file is deleted when the Track leaves; selecting the Track
        again re-requests the mix from its retained state.
        """
        self._mixer_statuses.pop(track_id, None)
        self._mixer_swaps.pop(track_id, None)
        self.service.stop_mix_preview(track_id)
        self._mixer_dry_sources.pop(track_id, None)
        self._leave_mixer_source(track_id)

    def _leave_mixer_source(self, track_id: str) -> None:
        """Pause the one player when it is carrying this Track's mix."""
        source = self._loaded_source
        if source is not None and source.track_id == track_id and not source.is_row:
            if self._player is not None:
                self._player.pause()
            self._is_playing = False
            self._position_s = 0.0
            self._loaded_source = None

    def _reset_mixer_for(self, track_id: str) -> None:
        """Drop a Track's Mixer state and source, as a new Separation does."""
        self._stop_mixer_for(track_id)
        self._mixer_dry_sources.pop(track_id, None)
        self._mixer_states.pop(track_id, None)

    def _resume_mixer_for(self, track_id: str) -> None:
        """Re-request a retained Mixer source when its Track is selected again."""
        if track_id not in self._mixer_on:
            return
        track = next(
            (item for item in self.service.snapshot().tracks if item.track_id == track_id),
            None,
        )
        if track is None:
            return
        view = self._effective_view(track)
        roles = self._mixer_roles(track, view)
        if not roles or not self.service.mix_preview_version_available(track, view.active.key):
            self._stop_mixer_for(track_id)
            return
        self.service.request_mix_preview(
            track,
            view.active.key,
            self._mixer_state(track_id, roles),
        )

    def _poll_mixer(self) -> None:
        """Reflect the selected Track's Mixer status and swap the one player when ready.

        Only the selected Track may take the transport: a suspended Track keeps
        its source intent until it is selected again. The card is rebuilt only
        when the status signature changes, so a poll does not restart playback.
        A re-render replaces the file under a loaded Mixer source and keeps the
        clock and play state; a paused player stays paused, and a failed render
        leaves the last good source loaded. A first ready mix lands at the
        position and play state a pending swap recorded.
        """
        for track_id in tuple(self._mixer_on):
            if track_id != self._selected_id:
                continue
            track = next(
                (item for item in self.service.snapshot().tracks if item.track_id == track_id),
                None,
            )
            if track is not None:
                view = self._effective_view(track)
                if not self.service.mix_preview_version_available(track, view.active.key):
                    self._mixer_off(track)
                    continue
            target = self.service.mix_preview_target(track_id)
            signature: MixerStatusSignature = (target.status, target.key, target.error_code)
            changed = self._mixer_statuses.get(track_id) != signature
            source = self._loaded_source
            loaded_mixer = (
                self._loaded_track_id == track_id and source is not None and not source.is_row
            )
            if target.status == "ready" and target.url:
                if loaded_mixer and source is not None and source.key == target.key:
                    if changed:
                        self._mixer_statuses[track_id] = signature
                        self._detail.refresh()
                    continue
                self._mixer_statuses[track_id] = signature
                replacement = TransportSource.for_mixer(track_id, target.key, target.url)
                if loaded_mixer:
                    self._start_source(
                        replacement,
                        position=self._position_s,
                        play=self._is_playing,
                    )
                else:
                    swap = self._mixer_swaps.pop(track_id, MixerSwap(0.0, True))
                    self._start_source(
                        replacement,
                        position=swap.position_s,
                        play=swap.playing,
                    )
                continue
            if not changed:
                continue
            self._mixer_statuses[track_id] = signature
            if loaded_mixer:
                self._detail.refresh()
            else:
                self._refresh_playback()

    def _loaded_row_is(self, track_id: str, preview: PreviewTarget) -> bool:
        """Whether the player already carries this Track's Output Preview."""
        source = self._loaded_source
        return (
            self._loaded_track_id == track_id
            and source is not None
            and source.is_row
            and source.key == preview.key
        )

    def _toggle_row(self, track: Track, row: OutputRowView) -> None:
        preview = row.preview
        if preview is None:
            return
        if row.role in ALL_STEM_ROLES:
            # A row play names the Stem the next M or S should act on; the
            # Original and Instrumental are playable but have no Mixer row.
            self._select_stem(track.track_id, row.role)
        self._remember_section_export(track.track_id, row)
        # A row play is a dry source: leaving the Mixer on would let the next
        # poll reclaim the player, so turn it off while keeping the gains.
        if track.track_id in self._mixer_on:
            self._stop_mixer_for(track.track_id)
        same = self._loaded_row_is(track.track_id, preview)
        if same and self._is_playing:
            self._pause()
            return
        resume, position = self._playback_start(track, same=same)
        self._start_preview(track, row, resume=resume, position=position)

    def _start_preview(
        self,
        track: Track,
        row: OutputRowView,
        *,
        resume: bool,
        position: float = 0.0,
    ) -> None:
        preview = row.preview
        if preview is None:
            return
        self._unavailable_previews.discard((track.track_id, preview.key))
        self._start_source(
            TransportSource.for_row(track.track_id, preview),
            resume=resume,
            position=position,
        )

    def _start_source(
        self,
        source: TransportSource,
        *,
        resume: bool = False,
        position: float = 0.0,
        play: bool = True,
    ) -> None:
        player = self._player
        if player is None or not self._playback_allowed():
            return
        if resume:
            player.play()
        else:
            player.pause()
            self._position_s = position
            player.set_source(source.url)
            # The element outlives the Track: set its clock explicitly so a
            # reused source cannot resume at the previous Track's position.
            player.seek(position)
            if play:
                player.play()
        self._loaded_track_id = source.track_id
        self._loaded_source = source
        self._is_playing = True if resume else play
        self._refresh_playback()

    def _pause(self) -> None:
        self._clear_section_play()
        if self._player is not None:
            self._player.pause()
        self._is_playing = False
        self._refresh_playback()

    def _on_time_update(self, event: events.GenericEventArguments) -> None:
        value = event.args
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return
        self._position_s = max(0.0, float(value))
        if self._loaded_track_id != self._selected_id:
            return
        if self._elapsed_label is not None:
            self._elapsed_label.set_text(formatting.format_duration(self._position_s))
        if self._seek_input is not None:
            # A prop write updates the native input's value attribute without
            # firing its input handler, so the clock cannot seek the player.
            self._seek_input.props(f"value={min(self._position_s, self._seek_max)}")

    def _on_ended(self) -> None:
        out = self._section_play_out_s
        self._clear_section_play()
        self._is_playing = False
        self._position_s = out if out is not None else 0.0
        self._refresh_playback()

    def _reconcile_playback(self) -> None:
        """Stop when a Job removed or replaced the file that is currently playing.

        Ask only about the loaded source: rebuilding every Output row here would
        re-read every render manifest on each poll. A non-row source has no
        Preview key the service can resolve, so its availability check is not
        the row check.
        """
        source = self._loaded_source
        if source is None or self._loaded_track_id is None:
            return
        track = next(
            (item for item in self.service.snapshot().tracks if item.track_id == source.track_id),
            None,
        )
        if track is None:
            self._mark_preview_unavailable(source.track_id)
            return
        if not source.is_row:
            if self._loaded_track_id not in self._mixer_on:
                return
            if self.service.mix_preview_available(track.track_id, source.key):
                return
            target = self.service.mix_preview_target(track.track_id)
            if target.status in ("rendering", "ready") and target.key != source.key:
                # A newer mix replaced this file; the poll swaps it in place.
                return
            self.service.stop_mix_preview(track.track_id)
            self._mixer_on.discard(track.track_id)
            self._mixer_dry_sources.pop(track.track_id, None)
            self._mark_preview_unavailable(track.track_id)
            return
        if not self.service.preview_available(track.track_id, source.key):
            self._mark_preview_unavailable(track.track_id)

    def _on_player_error(self) -> None:
        """The browser's ``<audio>`` error handler maps to playback.unavailable."""
        if self._loaded_track_id is None:
            return
        source = self._loaded_source
        if source is not None and not source.is_row:
            # Stop the Mixer before the dry fallback: leaving it on would make
            # the next poll reload the URL that just failed.
            self._stop_mixer_for(source.track_id)
        if source is not None:
            self._mark_preview_unavailable(source.track_id)

    def _mark_preview_unavailable(self, track_id: str) -> None:
        if self._player is not None:
            self._player.pause()
        source = self._loaded_source
        if source is not None:
            self._unavailable_previews.add((track_id, source.key))
        self._clear_section_play()
        self._is_playing = False
        self._position_s = 0.0
        self._loaded_track_id = None
        self._loaded_source = None
        fallback = self._fallback_version(track_id)
        if fallback is None:
            if self._player is not None:
                self._player.set_source("")
        else:
            key, fallback_source = fallback
            self._remember_version(track_id, key)
            if self._player is not None and self._playback_allowed():
                self._player.set_source(fallback_source.url)
                self._player.seek(0.0)
            self._loaded_track_id = fallback_source.track_id
            self._loaded_source = fallback_source
        toast(formatting.copy_for(errors.PLAYBACK_UNAVAILABLE).headline, type="negative")
        self._refresh_playback()

    def _fallback_version(self, track_id: str) -> tuple[str, TransportSource] | None:
        """Original first, then the other sets, then the active one."""
        track = next(
            (item for item in self.service.snapshot().tracks if item.track_id == track_id),
            None,
        )
        if track is None:
            return None
        view = self._effective_view(track)
        original = view.versions[0]
        if view.active.key == original.key:
            ordered = view.versions
        else:
            ordered = (
                original,
                *(version for version in view.versions[1:] if version.key != view.active.key),
                view.active,
            )
        for version in ordered:
            for row in version.outputs:
                if row.preview is None:
                    continue
                if self._preview_unavailable(track_id, row.preview):
                    continue
                return version.key, TransportSource.for_row(track_id, row.preview)
        return None

    def _player_on_track(self, track_id: str | None) -> bool:
        """Whether the one player is carrying this Track's loaded source."""
        source = self._loaded_source
        return (
            self._player is not None
            and source is not None
            and source.track_id == track_id
            and self._loaded_track_id == track_id
        )

    def _seek(self, event: events.GenericEventArguments) -> None:
        value = event.args
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return
        self._position_s = float(value)
        player = self._player
        if player is not None and self._player_on_track(self._selected_id):
            player.seek(self._position_s)
        if self._elapsed_label is not None:
            self._elapsed_label.set_text(formatting.format_duration(self._position_s))

    def _playback_allowed(self) -> bool:
        """Playback is independent of Jobs; only a degraded host blocks it."""
        return self.context.playback_available

    def _apply_play_enabled(
        self,
        button: ui.button,
        *,
        available: bool = True,
        attach_tooltip: bool = True,
    ) -> str | None:
        """Enable the control and report why it is unavailable, if it is.

        A caller that owns a shortcut hint passes ``attach_tooltip=False`` so the
        reason and the hint can share one tooltip instead of competing.
        """
        enabled = available and self._playback_allowed()
        button.set_enabled(enabled)
        if enabled:
            return None
        reason = (
            i18n.t("page.playback_unavailable_tooltip")
            if not self.context.playback_available
            else i18n.t("page.outputs_no_preview")
        )
        if attach_tooltip:
            button.tooltip(reason)
        return reason

    def _refresh_playback(self) -> None:
        self._tracks.refresh()
        self._detail.refresh()

    @ui.refreshable_method
    def _job_bar(self) -> None:
        snapshot = self._active_job()
        if snapshot is None:
            notice = self._export_notice
            if isinstance(notice, ExportBatchNotice):
                self._export_batch_status.build(
                    notice,
                    busy=self._busy(),
                    on_retry=self._retry_export_batch,
                    on_remaining=self._export_remaining_batch,
                    on_choose_folder=self._choose_export_batch_folder,
                    on_dismiss=self._dismiss_export,
                    diagnostics=self.context.diagnostics,
                    clipboard=self.context.clipboard,
                    open_path=self.context.open_path,
                )
            elif isinstance(notice, MixdownSuccess | MixdownFailure):
                self._export_status.build(
                    notice,
                    busy=self._busy(),
                    on_retry=self._retry_mixdown,
                    on_dismiss=self._dismiss_export,
                    on_choose_folder=self._choose_mixdown_location,
                    diagnostics=self.context.diagnostics,
                    clipboard=self.context.clipboard,
                    open_path=self.context.open_path,
                )
            elif isinstance(notice, SaveOriginalSuccess | SaveOriginalFailure):
                self._save_original_status.build(
                    notice,
                    busy=self._busy(),
                    on_retry=self._retry_save_original,
                    on_choose_location=self._choose_save_original_location,
                    on_dismiss=self._dismiss_export,
                    diagnostics=self.context.diagnostics,
                    clipboard=self.context.clipboard,
                    open_path=self.context.open_path,
                )
            elif notice is not None:
                self._export_status.build(
                    notice,
                    busy=self._busy(),
                    on_retry=self._retry_export,
                    on_dismiss=self._dismiss_export,
                    on_choose_folder=self._choose_export_folder,
                    diagnostics=self.context.diagnostics,
                    clipboard=self.context.clipboard,
                    open_path=self.context.open_path,
                )
            return
        with (
            ui.element("div")
            .classes("sf-jobbar")
            .props(f"role=region {aria_label(i18n.t('page.job_bar_aria_label'))}")
            .mark("job-bar")
        ):
            ui.element("span").classes("sf-dot is-run")
            label = self._job_label(snapshot.kind.value)
            text = formatting.job_line(snapshot, label=label)
            ui.label(text).classes("sf-job-text").mark("job-stage")
            detail = formatting.job_bar_detail(snapshot)
            if detail:
                ui.label(detail).classes("sf-job-detail").mark("job-detail")
            ui.linear_progress(value=float(snapshot.progress), show_value=False).classes(
                "sf-job-progress"
            )
            ui.label(i18n.t("page.job.percent", percent=round(snapshot.progress * 100))).classes(
                "sf-job-pct"
            ).mark("job-percent")
            (
                ui.button(i18n.t("common.cancel"), on_click=self._cancel_job, color=None)
                .props("flat dense no-caps size=sm " + focus_key("cancel-job"))
                .mark("cancel-job")
            )

    # -- load flow ----------------------------------------------------------

    async def _open_files(self, opener: str = "import-audio") -> None:
        if self._busy() or self._dialog_busy:
            return
        self._dialog_busy = True
        self._sync_actions()
        try:
            selected = await self.dialogs.choose_audio_files()
        except StemForgeError as error:
            self._show_error(error)
            selected = ()
        except Exception as error:  # pragma: no cover - defensive; no raw trace in UI
            self._show_error(StemForgeError(errors.INTERNAL_UNEXPECTED, str(error)))
            selected = ()
        finally:
            self._dialog_busy = False
        if selected:
            self._submit_paths(selected)
        self._sync_actions()
        self._refresh_all()
        restore_focus(opener, client=self._client)

    def _submit_paths(self, paths: Sequence[Path]) -> None:
        first_error: StemForgeError | None = None
        first_retry: Callable[[], str | None] | None = None
        submitted = False
        for path in paths:
            submit = partial(self.service.import_local, path)
            try:
                job_id = submit()
            except StemForgeError as error:
                if first_error is None:
                    first_error = error
                    first_retry = submit
                continue
            self._start_import_job(job_id, submit)
            submitted = True
        if first_error is not None:
            self._show_error(first_error, retry=first_retry)
        if submitted:
            self._notice = None
            self._notice_block.refresh()
            self._job_signature = None
            self._job_bar_visible = True
            self._job_bar.refresh()

    def _start_import_job(self, job_id: str, submit: Callable[[], str | None]) -> None:
        """Remember the request so a retryable failure can re-submit it exactly."""
        self._import_retries[job_id] = submit
        self._watch_job(job_id)

    def _watch_job(self, job_id: str) -> None:
        self._watched_jobs.add(job_id)
        self._reported_jobs.discard(job_id)
        self._export_notice = None

    def _on_youtube_submitted(self, job_id: str, url: str) -> None:
        """Mirror the local-import submit: watch the Job and show the bar."""
        self._close_youtube_dialog()
        self._start_import_job(job_id, lambda: self.service.submit_youtube(url))
        self._notice = None
        self._notice_block.refresh()
        self._job_signature = None
        self._job_bar_visible = True
        self._job_bar.refresh()
        self._sync_actions()

    def _open_youtube(self) -> None:
        """Open the YouTube import modal without moving the selection."""
        if self._busy() or not self.service.youtube_enabled():
            return
        if self._youtube_dialog is None:
            self._build_youtube_dialog()
        if self._youtube_dialog is not None:
            self._youtube_dialog.open()

    def _build_youtube_dialog(self) -> None:
        """Build the modal for one open; NiceGUI parents it to the client layout."""
        title = i18n.t("page.youtube_modal_title")
        dialog = titled_dialog(title)
        self._youtube_dialog = dialog
        dialog.on_value_change(self._on_youtube_dialog_change)
        with dialog, ui.card().classes("sf-card sf-youtube-modal").mark("youtube-modal"):
            with ui.row().classes("w-full items-center justify-between"):
                heading(title, level=2, css_class="sf-title")
                dismiss_button(dialog, on_click=self._close_youtube_dialog).mark(
                    "youtube-modal-close"
                )
            self._youtube_dialog_row = self._make_youtube_row(
                busy=self._busy(), focus_prefix="youtube-modal"
            )
            self._youtube_dialog_row.build()

    def _make_youtube_row(self, *, busy: bool, focus_prefix: str = "youtube") -> YouTubeRow:
        return YouTubeRow(
            self.service,
            busy=busy,
            declined=self._youtube_declined,
            focus_prefix=focus_prefix,
            on_submitted=self._on_youtube_submitted,
            on_declined=self._on_youtube_declined,
            diagnostics=self.context.diagnostics,
            clipboard=self.context.clipboard,
            open_path=self.context.open_path,
        )

    def _on_youtube_declined(self) -> None:
        """One declined consent disables every YouTube surface this session."""
        self._youtube_declined = True
        if self._youtube_row is not None:
            self._youtube_row.set_declined()
        if self._youtube_dialog_row is not None:
            self._youtube_dialog_row.set_declined()

    def _on_youtube_dialog_change(self, event: events.ValueChangeEventArguments[bool]) -> None:
        """Discard the dialog on any close, including backdrop and Escape."""
        if event.value:
            return
        dialog = self._youtube_dialog
        if dialog is None:
            return
        self._youtube_dialog = None
        self._youtube_dialog_row = None
        dialog.delete()
        restore_focus("youtube-action", client=self._client)

    def _close_youtube_dialog(self) -> None:
        if self._youtube_dialog is not None:
            self._youtube_dialog.close()

    # -- Restore ------------------------------------------------------------

    def _maybe_open_restore(self) -> None:
        """Offer the record once, before the user acts on the empty shell.

        The offer validates committed manifests, so computing it here keeps the
        check after the startup sweep and cache-cap pass.
        """
        if self.context.restore_dismissed or self.service.snapshot().tracks:
            return
        offer = self.service.restore_offer()
        if not offer.available or not offer.entries:
            return
        self._open_restore_offer(offer)

    def _open_restore_offer(self, offer: RestoreOfferView) -> None:
        dialog = titled_dialog(i18n.t("restore.title"))
        self._restore_dialog = dialog
        self._restore_checks = {}
        self._restore_confirm = None
        dialog.on_value_change(self._on_restore_dialog_change)
        with dialog, ui.card().classes("sf-card sf-restore-modal").mark("restore-modal"):
            with ui.row().classes("w-full items-center justify-between"):
                heading(i18n.t("restore.title"), level=2, css_class="sf-title")
                dismiss_button(dialog).mark("restore-close")
            ui.label(i18n.t("restore.body")).classes("sf-lede")
            with ui.element("div").classes("sf-restore-list").mark("restore-list"):
                for index, candidate in enumerate(offer.entries):
                    with (
                        ui.element("div")
                        .classes("sf-restore-row")
                        .mark("restore-row", f"restore-row-{index}")
                    ):
                        check = (
                            ui.checkbox(value=True, on_change=self._on_restore_check_change)
                            .props(
                                "dense "
                                + aria_label(i18n.t("restore.check_aria", title=candidate.title))
                            )
                            .mark("restore-check", f"restore-check-{candidate.source_id}")
                        )
                        (
                            ui.icon(formatting.track_icon(candidate.origin_kind))
                            .classes("sf-restore-icon")
                            .mark("restore-icon", f"restore-icon-{candidate.source_id}")
                        )
                        ui.label(candidate.title).classes("sf-restore-title").mark(
                            "restore-title", f"restore-title-{candidate.source_id}"
                        )
                    self._restore_checks[candidate.source_id] = check
            if offer.pruned:
                (
                    ui.label(i18n.t("restore.pruned", count=offer.pruned))
                    .classes("sf-fineprint")
                    .mark("restore-pruned")
                )
            with ui.row().classes("w-full justify-end gap-2"):
                (
                    ui.button(
                        i18n.t("restore.clear_list"),
                        on_click=self._clear_restore_list,
                        color=None,
                    )
                    .props("flat no-caps")
                    .mark("restore-clear-list")
                )
                (
                    ui.button(i18n.t("restore.not_now"), on_click=dialog.close, color=None)
                    .props("flat no-caps")
                    .mark("restore-not-now")
                )
                confirm = (
                    ui.button(i18n.t("restore.restore_selected"), on_click=self._restore_selected)
                    .props("unelevated no-caps")
                    .mark("restore-confirm")
                )
                confirm.set_enabled(True)
                self._restore_confirm = confirm
        dialog.open()

    def _on_restore_check_change(
        self, _event: events.ValueChangeEventArguments[bool | None]
    ) -> None:
        self._update_restore_confirm()

    def _update_restore_confirm(self) -> None:
        """Restore needs at least one checked row; every row starts checked."""
        confirm = self._restore_confirm
        if confirm is None:
            return
        confirm.set_enabled(any(bool(check.value) for check in self._restore_checks.values()))

    def _on_restore_dialog_change(self, event: events.ValueChangeEventArguments[bool]) -> None:
        """Treat every close path, including Escape and the backdrop, as Not now."""
        if event.value:
            return
        dialog = self._restore_dialog
        if dialog is None:
            return
        self.context.restore_dismissed = True
        self._restore_dialog = None
        self._restore_checks = {}
        self._restore_confirm = None
        dialog.delete()

    def _clear_restore_list(self) -> None:
        """Delete only the record, then reveal the normal empty state."""
        if self._restore_dialog is None:
            return
        self.service.clear_restore()
        toast(i18n.t("restore.cleared"), type="positive")
        self._restore_dialog.close()

    def _restore_selected(self) -> None:
        """Reopen the checked Tracks from the cache and show the newest one."""
        dialog = self._restore_dialog
        if dialog is None:
            return
        selected = [
            source_id for source_id, check in self._restore_checks.items() if bool(check.value)
        ]
        if not selected:
            return
        outcome = self.service.restore_tracks(selected)
        for restored in outcome.restored:
            self._active_key[restored.track.track_id] = restored.version_key
        if outcome.restored:
            self._select_track(outcome.restored[-1].track.track_id)
        if outcome.skipped:
            toast(i18n.t("restore.partial_failure", count=outcome.skipped), type="warning")
        dialog.close()

    def _retry_import(self) -> None:
        """Re-submit the identical import request, no dialog."""
        notice = self._notice
        if notice is None or notice.retry is None or self._busy():
            return
        submit = notice.retry
        self._notice = None
        self._notice_block.refresh()
        try:
            job_id = submit()
        except StemForgeError as error:
            self._show_error(error, retry=submit)
            self._refresh_all()
            return
        if job_id is not None:
            self._start_import_job(job_id, submit)
            self._job_signature = None
            self._job_bar_visible = True
            self._job_bar.refresh()
        self._refresh_all()

    def _clear_cache(self) -> None:
        """Offer the cache action beside a disk-full failure."""
        if self._busy():
            return
        try:
            report = self.service.clear_cache()
        except StemForgeError as error:
            self._show_error(error)
            return
        toast(
            i18n.t("page.cache_cleared", size=formatting.format_bytes(report.freed_bytes)),
            type="positive",
        )
        self._refresh_all()

    def _pitch_job_started(
        self,
        job_id: str,
        track_id: str,
        semitones: int,
        scope: RenderScope,
        speed_percent: int = NEUTRAL_SPEED_PERCENT,
    ) -> None:
        """Record which Track and request a Render Job belongs to."""
        self._pitch_jobs[job_id] = PitchJobSpec(
            track_id=track_id,
            semitones=semitones,
            scope=scope,
            speed_percent=speed_percent,
        )
        self._pitch.clear_failure(track_id)
        self._watch_job(job_id)
        self._job_signature = None
        self._job_bar_visible = True
        self._job_bar.refresh()
        self._refresh_all()

    def _separation_job_started(
        self,
        job_id: str,
        kind: str,
        track_id: str | None,
    ) -> None:
        """Watch a Separation or model-install Job started by the card."""
        if kind == "separate" and track_id is not None:
            self._separation_jobs[job_id] = track_id
            self._separation.clear_failure(track_id)
        self._watch_job(job_id)
        self._job_signature = None
        self._job_bar_visible = True
        self._job_bar.refresh()
        self._refresh_all()

    # -- export -------------------------------------------------------------

    def _open_export(
        self,
        track: Track,
        *,
        export_key: str | None,
        opener: str = "export-action",
    ) -> None:
        if self._busy() or export_key is None:
            return
        self._export_sheet.open(
            track,
            target_key=export_key,
            options=ExportOpenOptions(opener=opener),
        )

    def _open_export_batch(
        self,
        track: Track,
        *,
        version_key: str,
        opener: str = "outputs-export-all",
    ) -> None:
        if self._busy():
            return
        self._export_sheet.open_batch(
            track,
            version_key=version_key,
            options=ExportOpenOptions(opener=opener),
        )

    def _open_mixdown_export(self, track: Track, view: TrackOutputView) -> None:
        """Freeze the active version's mix inputs and open the Mixdown sheet.

        Only a Separation for this Track (or a save already in flight) refuses
        the sheet; an unrelated Job leaves the frozen Mixer balance open.
        """
        if self._export_sheet.saving or self._active_separation_job(track.track_id) is not None:
            return
        version_key = view.active.key
        duration_s = duration_or(view.active.duration_s, track.duration_s) or 0.0
        section = self._fitted_section_value(track, version_key, duration_s)
        snapshot = self.service.freeze_mixdown(
            track,
            version_key,
            self._mixer_state(track.track_id, self._mixer_roles(track, view)),
            section,
        )
        if snapshot is None:
            return
        clip_peak = self.service.mixdown_clip_peak(snapshot)
        self._export_sheet.open_mixdown(
            track,
            snapshot=snapshot,
            version_label=view.active.label,
            clip_peak_dbfs=clip_peak,
            options=ExportOpenOptions(opener="mixer-export"),
        )

    def _mixdown_job_started(self, job_id: str, spec: MixdownSpec) -> None:
        self._mixdown_jobs[job_id] = spec
        self._export_notice = None
        self._watch_job(job_id)
        self._job_signature = None
        self._job_bar_visible = True
        self._job_bar.refresh()
        self._refresh_all()

    def _finish_mixdown_job(self, snapshot: JobView) -> None:
        spec = self._mixdown_jobs.pop(snapshot.job_id, None)
        if spec is None:
            return
        if snapshot.state.value == "succeeded":
            result = self.service.export_result(snapshot.job_id)
            if result is None:
                self._export_notice = MixdownFailure(
                    spec,
                    failure=JobFailure(errors.INTERNAL_UNEXPECTED),
                )
            else:
                self._export_notice = MixdownSuccess(spec, result.path)
                with contextlib.suppress(OSError):
                    self.service.remember_export_dir(result.path.parent)
                toast(i18n.t("page.exported_to", path=result.path), type="positive")
        elif snapshot.state.value == "failed":
            failure = JobFailure.from_job(
                snapshot,
                fallback_code=errors.INTERNAL_UNEXPECTED,
            )
            self._export_notice = MixdownFailure(spec, failure=failure)
            reason = (
                "export"
                if failure.code == errors.STORAGE_DISK_FULL
                else formatting.reason_from_detail(failure.detail)
            )
            toast(
                formatting.copy_for(
                    failure.code,
                    reason,
                    context=failure.context,
                ).headline,
                type="negative",
            )
        elif snapshot.state.value == "cancelled":
            toast(i18n.t("page.export_cancelled"), type="info")
        self._job_bar.refresh()
        self._refresh_all()

    def _retry_mixdown(self) -> None:
        notice = self._export_notice
        if not isinstance(notice, MixdownFailure) or self._busy():
            return
        spec = notice.spec
        try:
            job_id = self.service.submit_mixdown(
                spec.track_id,
                spec.snapshot,
                spec.fmt,
                spec.destination_dir,
                destination_name=spec.destination_name,
                template=spec.template,
                normalize=spec.normalize,
            )
        except StemForgeError as error:
            self._export_notice = MixdownFailure(
                spec,
                failure=JobFailure.from_error(error),
            )
            self._job_bar.refresh()
            return
        self._mixdown_job_started(job_id, spec)

    def _choose_mixdown_location(self) -> None:
        """Reopen the Mixdown sheet at the failed destination, same snapshot."""
        notice = self._export_notice
        if not isinstance(notice, MixdownFailure) or self._busy():
            return
        spec = notice.spec
        track = next(
            (item for item in self.service.snapshot().tracks if item.track_id == spec.track_id),
            None,
        )
        if track is None:
            return
        view = self._effective_view(track, spec.snapshot.version_key)
        clip_peak = self.service.mixdown_clip_peak(spec.snapshot)
        self._export_sheet.open_mixdown(
            track,
            snapshot=spec.snapshot,
            version_label=view.active.label,
            clip_peak_dbfs=clip_peak,
            options=ExportOpenOptions(
                directory=spec.destination_dir,
                template=spec.template,
                opener="export-choose-folder",
            ),
        )

    def _export_batch_job_started(self, job_id: str, spec: ExportBatchSpec) -> None:
        self._export_batches[job_id] = spec
        self._export_notice = None
        self._watch_job(job_id)
        self._job_signature = None
        self._job_bar_visible = True
        self._job_bar.refresh()
        self._refresh_all()

    def _finish_export_batch_job(self, snapshot: JobView) -> None:
        spec = self._export_batches.pop(snapshot.job_id, None)
        if spec is None:
            return
        result = self.service.export_batch_result(snapshot.job_id)
        if result is None:
            # The record is created before submission; a missing one can only
            # mean a defensive path. Keep every planned item visible.
            result = ExportBatchResult(
                track_id=spec.track_id,
                source_id=spec.source_id,
                version_key=spec.version_key,
                format=spec.fmt,
                destination_dir=spec.destination_dir,
                items=tuple(
                    ExportBatchItem(
                        key=key,
                        state=ExportBatchItemState.NOT_EXPORTED,
                        label=LabelRef(key=role_label_key(key.rsplit(":", 1)[-1])),
                    )
                    for key in spec.target_keys
                ),
            )
        cancelled = snapshot.state.value == "cancelled"
        failure = (
            JobFailure.from_job(snapshot, fallback_code=errors.INTERNAL_UNEXPECTED)
            if snapshot.state.value == "failed"
            else None
        )
        aborted = failure is not None and failure.code in errors.EXPORT_BATCH_ABORT_CODES
        notice = ExportBatchNotice(
            spec,
            result,
            cancelled=cancelled,
            aborted=aborted,
            failure=failure,
        )
        self._export_notice = notice
        headline = formatting.export_batch_headline(
            written=len(result.written),
            failed=len(result.failed),
            not_exported=len(result.not_exported),
            cancelled=cancelled,
            destination=result.destination_dir,
        )
        if result.items and len(result.written) == len(result.items):
            toast(headline, type="positive")
        elif cancelled:
            toast(headline, type="info")
        else:
            toast(headline, type="negative")
        self._job_bar.refresh()
        self._refresh_all()

    def _retry_export_batch(self) -> None:
        notice = self._export_notice
        if not isinstance(notice, ExportBatchNotice) or self._busy():
            return
        keys = notice.result.retry_keys
        if keys:
            self._resubmit_export_batch(notice.spec, keys)

    def _export_remaining_batch(self) -> None:
        notice = self._export_notice
        if not isinstance(notice, ExportBatchNotice) or self._busy():
            return
        keys = notice.result.remaining_keys
        if keys:
            self._resubmit_export_batch(notice.spec, keys)

    async def _choose_export_batch_folder(self) -> None:
        notice = self._export_notice
        if not isinstance(notice, ExportBatchNotice) or self._busy():
            return
        try:
            folder = await self._folder_dialog.choose_folder(directory=notice.spec.destination_dir)
        except StemForgeError as error:
            self._show_error(error)
            restore_focus("export-batch-choose-folder", client=self._client)
            return
        except Exception as error:  # pragma: no cover - defensive; no raw trace in UI
            self._show_error(StemForgeError(errors.INTERNAL_UNEXPECTED, str(error)))
            restore_focus("export-batch-choose-folder", client=self._client)
            return
        if folder is None:
            restore_focus("export-batch-choose-folder", client=self._client)
            return
        with contextlib.suppress(OSError):
            self.service.remember_export_dir(folder)
        keys = notice.result.remaining_keys
        if keys:
            self._resubmit_export_batch(replace(notice.spec, destination_dir=folder), keys)

    def _resubmit_export_batch(
        self,
        spec: ExportBatchSpec,
        keys: Sequence[str],
    ) -> None:
        try:
            job_id = self.service.submit_export_batch(
                spec.track_id,
                spec.version_key,
                spec.fmt,
                spec.destination_dir,
                target_keys=keys,
                section=spec.section,
                template=spec.template,
                normalize=spec.normalize,
            )
        except StemForgeError as error:
            self._show_error(error)
            return
        self._export_batch_job_started(job_id, replace(spec, target_keys=tuple(keys)))

    def _save_original_job_started(self, job_id: str, spec: SaveOriginalSpec) -> None:
        self._save_original_jobs[job_id] = spec
        self._export_notice = None
        self._watch_job(job_id)
        self._job_signature = None
        self._job_bar_visible = True
        self._job_bar.refresh()
        self._refresh_all()

    def _finish_save_original_job(self, snapshot: JobView) -> None:
        spec = self._save_original_jobs.pop(snapshot.job_id, None)
        if spec is None:
            return
        if snapshot.state.value == "succeeded":
            result = self.service.save_original_result(snapshot.job_id)
            if result is None:
                self._export_notice = SaveOriginalFailure(
                    spec,
                    failure=JobFailure(errors.INTERNAL_UNEXPECTED),
                )
            else:
                self._export_notice = SaveOriginalSuccess(spec, result.path)
                toast(
                    i18n.t("page.save_original_saved_to", path=result.path),
                    type="positive",
                )
        elif snapshot.state.value == "failed":
            failure = JobFailure.from_job(
                snapshot,
                fallback_code=errors.INTERNAL_UNEXPECTED,
            )
            self._export_notice = SaveOriginalFailure(spec, failure=failure)
            reason = (
                "export"
                if failure.code == errors.STORAGE_DISK_FULL
                else formatting.reason_from_detail(failure.detail)
            )
            toast(
                formatting.copy_for(
                    failure.code,
                    reason,
                    context=failure.context,
                ).headline,
                type="negative",
            )
        elif snapshot.state.value == "cancelled":
            toast(i18n.t("page.save_original_cancelled"), type="info")
        self._job_bar.refresh()
        self._refresh_all()

    def _retry_save_original(self) -> None:
        notice = self._export_notice
        if not isinstance(notice, SaveOriginalFailure) or self._busy():
            return
        spec = notice.spec
        try:
            job_id = self.service.submit_save_original(
                spec.track_id,
                spec.destination_dir,
                destination_name=spec.destination_name,
            )
        except StemForgeError as error:
            self._export_notice = SaveOriginalFailure(
                spec,
                failure=JobFailure.from_error(error),
            )
            self._job_bar.refresh()
            return
        self._save_original_job_started(job_id, spec)

    async def _choose_save_original_location(self) -> None:
        notice = self._export_notice
        if not isinstance(notice, SaveOriginalFailure) or self._busy():
            return
        spec = notice.spec
        try:
            selection = await self._save_dialog.save_audio_file(
                default_name=spec.destination_name,
                suffix=spec.suffix,
                directory=spec.destination_dir,
                native=True,
            )
        except StemForgeError as error:
            self._show_error(error)
            restore_focus("save-original-choose-location", client=self._client)
            return
        except Exception as error:  # pragma: no cover - defensive; no raw trace in UI
            self._show_error(StemForgeError(errors.INTERNAL_UNEXPECTED, str(error)))
            restore_focus("save-original-choose-location", client=self._client)
            return
        if isinstance(selection, SaveRefusal):
            toast(formatting.save_refusal_copy(selection.reason), type="warning")
            restore_focus("save-original-choose-location", client=self._client)
            return
        if selection is None:
            restore_focus("save-original-choose-location", client=self._client)
            return
        updated = replace(
            spec,
            destination_dir=selection.path.parent,
            destination_name=selection.path.name,
            corrected=selection.corrected,
        )
        if selection.corrected:
            toast(
                i18n.t("page.save_original_extension_changed", suffix=updated.suffix),
                type="info",
            )
        try:
            job_id = self.service.submit_save_original(
                updated.track_id,
                updated.destination_dir,
                destination_name=updated.destination_name,
            )
        except StemForgeError as error:
            self._export_notice = SaveOriginalFailure(
                updated,
                failure=JobFailure.from_error(error),
            )
            self._job_bar.refresh()
            restore_focus("save-original-choose-location", client=self._client)
            return
        self._save_original_job_started(job_id, updated)

    def _export_job_started(self, job_id: str, spec: ExportSpec) -> None:
        self._export_jobs[job_id] = spec
        self._export_notice = None
        self._watch_job(job_id)
        self._job_signature = None
        self._job_bar_visible = True
        self._job_bar.refresh()
        self._refresh_all()

    def _finish_export_job(self, snapshot: JobView) -> None:
        spec = self._export_jobs.pop(snapshot.job_id, None)
        if spec is None:
            return
        if snapshot.state.value == "succeeded":
            result = self.service.export_result(snapshot.job_id)
            if result is None:
                self._export_notice = ExportFailure(
                    spec,
                    failure=JobFailure(errors.INTERNAL_UNEXPECTED),
                )
            else:
                self._export_notice = ExportSuccess(spec, result.path)
                with contextlib.suppress(OSError):
                    self.service.remember_export_dir(result.path.parent)
                toast(i18n.t("page.exported_to", path=result.path), type="positive")
        elif snapshot.state.value == "failed":
            failure = JobFailure.from_job(
                snapshot,
                fallback_code=errors.INTERNAL_UNEXPECTED,
            )
            self._export_notice = ExportFailure(spec, failure=failure)
            reason = (
                "export"
                if failure.code == errors.STORAGE_DISK_FULL
                else formatting.reason_from_detail(failure.detail)
            )
            toast(
                formatting.copy_for(
                    failure.code,
                    reason,
                    context=failure.context,
                ).headline,
                type="negative",
            )
        elif snapshot.state.value == "cancelled":
            toast(i18n.t("page.export_cancelled"), type="info")
        self._job_bar.refresh()
        self._refresh_all()

    def _retry_export(self) -> None:
        notice = self._export_notice
        if not isinstance(notice, ExportFailure) or self._busy():
            return
        spec = notice.spec
        try:
            job_id = self.service.submit_export(
                spec.track_id,
                spec.target_key,
                spec.fmt,
                spec.destination_dir,
                destination_name=spec.destination_name,
                section=spec.section,
                template=spec.template,
                normalize=spec.normalize,
            )
        except StemForgeError as error:
            self._export_notice = ExportFailure(
                spec,
                failure=JobFailure.from_error(error),
            )
            self._job_bar.refresh()
            return
        self._export_job_started(job_id, spec)

    def _dismiss_export(self) -> None:
        self._export_notice = None
        self._job_bar.refresh()

    def _choose_export_folder(self) -> None:
        """Reopen the sheet at the failed destination for another location."""
        notice = self._export_notice
        if not isinstance(notice, ExportFailure) or self._busy():
            return
        track = next(
            (
                item
                for item in self.service.snapshot().tracks
                if item.track_id == notice.spec.track_id
            ),
            None,
        )
        if track is None:
            return
        if notice.spec.section is not None:
            self._export_sheet.open_section(
                track,
                target_key=notice.spec.target_key,
                version_key=notice.spec.version_key or "original",
                section=notice.spec.section,
                options=ExportOpenOptions(
                    directory=notice.spec.destination_dir,
                    template=notice.spec.template,
                    opener="export-choose-folder",
                ),
            )
            return
        self._export_sheet.open(
            track,
            target_key=notice.spec.target_key,
            options=ExportOpenOptions(
                directory=notice.spec.destination_dir,
                template=notice.spec.template,
                opener="export-choose-folder",
            ),
        )

    def _open_recent(self, entry: RecentEntry) -> None:
        if self._busy():
            return
        if entry.origin_kind is OriginKind.YOUTUBE and not self.service.youtube_enabled():
            toast(i18n.t("page.youtube_off"), type="info")
            return
        submit = partial(self.service.open_recent, entry.source_id)
        try:
            job_id = submit()
        except StemForgeError as error:
            self._show_error(error, retry=submit)
            self._refresh_all()
            return
        if job_id is not None:
            self._start_import_job(job_id, submit)
            self._notice = None
            self._notice_block.refresh()
            self._job_signature = None
            self._job_bar_visible = True
            self._job_bar.refresh()
            self._sync_actions()

    def _cancel_job(self) -> None:
        snapshot = self._active_job()
        if snapshot is None:
            return
        self.service.cancel_job(snapshot.job_id)
        if snapshot.kind.value == "separate":
            toast(i18n.t("page.separation_cancelled"), type="info")
        elif snapshot.kind.value == "model_install":
            toast(i18n.t("page.model_download_cancelled"), type="info")
        self._job_bar.refresh()
        self._separation.observe(None)

    def _cancel_active_job(self) -> None:
        """The card's Cancel buttons use the same one-Job cancellation path."""
        self._cancel_job()

    def poll(self) -> None:
        self._sync_recent_availability()
        snapshot = self._active_job()
        self._separation.observe(snapshot)
        if snapshot is not None:
            self._watch_job(snapshot.job_id)
            signature = (
                snapshot.job_id,
                snapshot.state.value,
                round(snapshot.progress * 1000),
                snapshot.stage,
                snapshot.detail or "",
            )
            if signature != self._job_signature or not self._job_bar_visible:
                self._job_signature = signature
                self._job_bar_visible = True
                self._job_bar.refresh()
        elif self._job_bar_visible:
            self._job_signature = None
            self._job_bar_visible = False
            self._job_bar.refresh()

        self._announce_job(snapshot)
        self._process_finished_jobs()
        self._reconcile_playback()
        self._poll_mixer()
        self._sync_actions()

    def _process_finished_jobs(self) -> None:
        for job_id in tuple(self._watched_jobs):
            try:
                snapshot = self.service.job_snapshot(job_id)
            except KeyError:
                self._watched_jobs.discard(job_id)
                self._pitch_jobs.pop(job_id, None)
                self._separation_jobs.pop(job_id, None)
                self._mixdown_jobs.pop(job_id, None)
                self._import_retries.pop(job_id, None)
                continue
            if not snapshot.finished:
                continue
            self._watched_jobs.discard(job_id)
            if job_id in self._reported_jobs:
                continue
            self._reported_jobs.add(job_id)
            if snapshot.kind.value == "render_pitch":
                self._finish_pitch_job(snapshot)
                continue
            if snapshot.kind.value == "separate":
                self._finish_separation_job(snapshot)
                continue
            if snapshot.kind.value == "model_install":
                self._finish_model_job(snapshot)
                continue
            if snapshot.kind.value == "export":
                if job_id in self._mixdown_jobs:
                    self._finish_mixdown_job(snapshot)
                else:
                    self._finish_export_job(snapshot)
                continue
            if snapshot.kind.value == "export_batch":
                self._finish_export_batch_job(snapshot)
                continue
            if snapshot.kind.value == "save_original":
                self._finish_save_original_job(snapshot)
                continue
            retry = self._import_retries.pop(job_id, None)
            if snapshot.state.value == "succeeded":
                self._on_import_success(snapshot)
            elif snapshot.state.value == "failed":
                self._on_import_failure(snapshot, retry=retry)
            elif snapshot.state.value == "cancelled":
                toast(i18n.t("page.import_cancelled"), type="info")
                self._refresh_all()

    def _finish_separation_job(self, snapshot: JobView) -> None:
        """Route a Separation outcome to the card; artifacts are the only truth."""
        track_id = self._separation_jobs.pop(snapshot.job_id, None)
        self._separation.observe(None)
        if track_id is None:
            return
        if snapshot.state.value == "failed":
            self._separation.record_failure(
                track_id,
                JobFailure.from_job(
                    snapshot,
                    fallback_code=errors.INTERNAL_UNEXPECTED,
                ),
            )
        elif snapshot.state.value == "cancelled":
            self._separation.clear_failure(track_id)
        else:
            self._separation.record_success(track_id)
            # A new Separation is a new Stem set: its Mixer starts neutral and
            # off, while a failed or cancelled run leaves the old state alone.
            self._reset_mixer_for(track_id)
        self._refresh_all()

    def _finish_model_job(self, snapshot: JobView) -> None:
        """On a successful install, resubmit a pending Separation exactly once."""
        self._separation.observe(None)
        if snapshot.state.value == "failed":
            self._separation.record_model_failure(
                JobFailure.from_job(
                    snapshot,
                    fallback_code=errors.SEPARATION_MODEL_DOWNLOAD_FAILED,
                )
            )
            self._refresh_all()
            return
        if snapshot.state.value == "cancelled":
            self._separation.model_installed(snapshot.result_keys.get("model"))
            self._refresh_all()
            return
        installed_model = snapshot.result_keys.get("model")
        self._separation.model_installed(installed_model)
        pending = self.service.pending_separation_track_id()
        pending_model = self.service.pending_separation_model()
        # A different model's install leaves the latch for the model the
        # Separation actually asked for; only that model's success resubmits.
        if pending is not None and (installed_model is None or pending_model == installed_model):
            track = next(
                (item for item in self.service.snapshot().tracks if item.track_id == pending),
                None,
            )
            if track is not None:
                try:
                    job_id = self.service.resubmit_pending_separation(track)
                except StemForgeError as error:
                    self._separation.record_failure(
                        track.track_id,
                        JobFailure.from_error(error),
                    )
                else:
                    if job_id is not None:
                        self._separation_job_started(job_id, "separate", track.track_id)
        self._refresh_all()

    def _finish_pitch_job(self, snapshot: JobView) -> None:
        """Route a Render outcome to the Pitch card; the view only moves on success."""
        spec = self._pitch_jobs.pop(snapshot.job_id, None)
        if spec is None:
            return
        if snapshot.state.value == "failed":
            self._pitch.record_failure(
                spec.track_id,
                JobFailure.from_job(
                    snapshot,
                    fallback_code=errors.INTERNAL_UNEXPECTED,
                ),
                spec.semitones,
                spec.scope,
                spec.speed_percent,
            )
            self._refresh_all()
            return
        if snapshot.state.value == "cancelled":
            self._refresh_all()
            return
        self._pitch.clear_failure(spec.track_id)
        render_key = snapshot.result_keys.get("render_key")
        if render_key:
            self._select_version(spec.track_id, render_key)
        self._refresh_all()

    def _on_import_success(self, snapshot: JobView) -> None:
        track_id = snapshot.result_keys.get("track_id")
        if track_id is not None:
            if self._selected_id is not None and self._selected_id != track_id:
                self._suspend_mixer_for(self._selected_id)
                self.service.clear_section(self._selected_id)
            self._selected_id = track_id
            self._remember_version(track_id, "original")
            self._reset_mixer_for(track_id)
            self._unavailable_previews = {
                pair for pair in self._unavailable_previews if pair[0] != track_id
            }
        self._notice = None
        self._notice_block.refresh()
        self._refresh_all()

    def _on_import_failure(
        self,
        snapshot: JobView,
        *,
        retry: Callable[[], str | None] | None = None,
    ) -> None:
        origin = OriginKind.YOUTUBE if snapshot.kind.value == "import_youtube" else OriginKind.FILE
        failure = JobFailure.from_job(
            snapshot,
            fallback_code=errors.INTERNAL_UNEXPECTED,
        )
        copy = formatting.copy_for(
            failure.code,
            formatting.reason_from_detail(failure.detail),
            context=failure.context,
            origin=origin,
        )
        toast(copy.headline, type="negative")
        self._notice = Notice(
            failure=failure,
            origin=origin,
            retry=retry if failure.retryable else None,
        )
        self._notice_block.refresh()
        self._refresh_all()

    def _show_error(
        self,
        error: StemForgeError,
        *,
        retry: Callable[[], str | None] | None = None,
    ) -> None:
        failure = JobFailure.from_error(error)
        copy = formatting.copy_for(
            failure.code,
            formatting.reason_from_detail(failure.detail),
            context=failure.context,
        )
        toast(copy.headline, type="negative")
        self._notice = Notice(
            failure=failure,
            retry=retry if failure.retryable else None,
        )
        self._notice_block.refresh()

    # -- native drop --------------------------------------------------------

    def _install_drop_handler(self) -> None:
        global _drop_target, _drop_installed
        _drop_target = self
        if _drop_installed:
            return
        app.native.on("drop", _dispatch_drop)
        _drop_installed = True

    def handle_drop(self, paths: Sequence[object]) -> None:
        if self._client is None or self._client.is_deleted:
            return
        with self._client:
            self._handle_drop(paths)

    def _handle_drop(self, paths: Sequence[object]) -> None:
        if self._busy():
            return
        selection = filter_drop_paths(paths)
        if selection.accepted:
            self._submit_paths(selection.accepted)
        if selection.ignored:
            toast(
                i18n.t("page.drop_unusable_audio", import_label=i18n.t("page.import_audio")),
                type="info",
            )
        self._sync_actions()
        self._refresh_all()

    # -- remove and recent --------------------------------------------------

    def _confirm_remove(self, track: Track) -> None:
        title = i18n.t("page.remove_track_title", title=track.title)
        with (
            titled_dialog(title) as dialog,
            ui.card().classes("sf-card").mark("remove-dialog"),
        ):
            heading(title, level=2, css_class="sf-title")
            ui.label(i18n.t("page.remove_track_body")).classes("sf-lede")
            with ui.row().classes("w-full justify-end gap-2"):
                ui.button(i18n.t("common.cancel"), on_click=dialog.close, color=None).props(
                    "flat no-caps"
                )
                (
                    ui.button(
                        i18n.t("common.remove"),
                        on_click=lambda: self._remove_track(track, dialog),
                    )
                    .props("unelevated no-caps color=negative")
                    .mark("confirm-remove")
                )
        dialog.open()

    def _remove_track(self, track: Track, dialog: ui.dialog) -> None:
        dialog.close()
        self._reset_mixer_for(track.track_id)
        self._selected_stem.pop(track.track_id, None)
        self._section_export_keys.pop(track.track_id, None)
        self.service.clear_section(track.track_id)
        if self._loaded_track_id == track.track_id:
            self._pause()
            self._loaded_track_id = None
            self._loaded_source = None
        if self._track_owns_active_job(track.track_id):
            toast(i18n.t("page.removing"), type="info")
        try:
            self.service.remove_track(track.track_id)
        except StemForgeError as error:
            self._show_error(error)
            return
        if self._selected_id == track.track_id:
            remaining = self.service.snapshot().tracks
            self._selected_id = remaining[0].track_id if remaining else None
        self._active_key.pop(track.track_id, None)
        self._show_all_stems.discard(track.track_id)
        self._export_jobs = {
            job_id: spec
            for job_id, spec in self._export_jobs.items()
            if spec.track_id != track.track_id
        }
        self._export_batches = {
            job_id: spec
            for job_id, spec in self._export_batches.items()
            if spec.track_id != track.track_id
        }
        if self._export_notice is not None and self._export_notice.spec.track_id == track.track_id:
            self._export_notice = None
        self._unavailable_previews = {
            (track_id, key)
            for track_id, key in self._unavailable_previews
            if track_id != track.track_id
        }
        self._separation.forget_track(track.track_id)
        self._refresh_all()
        restore_focus(client=self._client)

    def _remove_recent(self, entry: RecentEntry) -> None:
        self.service.remove_recent(entry.source_id)
        self._recent.refresh()

    def _toggle_recent(self) -> None:
        self._recent_expanded = not self._recent_expanded
        self._recent.refresh()

    def _dismiss_recovery(self) -> None:
        self.context.recovery_dismissed = True
        self._banner.refresh()

    def _refresh_detail(self) -> None:
        """Rebuild the detail region after the model inventory changes."""
        self._detail.refresh()

    def _open_settings(self, opener: str | None = None) -> None:
        if opener is not None:
            self._settings_opener = opener
        self._open_in_dialog_host(
            lambda: SettingsDialog(
                self.service,
                on_language_change=self.context.on_language_change or self._reload_page,
                on_youtube_toggle=self._on_youtube_toggle,
                on_keyboard_shortcuts_toggle=self._on_shortcuts_toggle,
                on_model_change=self._refresh_detail,
                preview_track=self._selected_track,
                preview_section=self._selected_section,
                open_path=self.context.open_path,
                diagnostics=self.context.diagnostics,
                clipboard=self.context.clipboard,
            ).open()
        )

    def _open_about(self) -> None:
        self._open_in_dialog_host(
            lambda: AboutDialog(self.service, open_path=self.context.open_path).open()
        )

    def _open_shortcuts(self) -> None:
        self._open_in_dialog_host(self._build_shortcuts_dialog)

    def _build_shortcuts_dialog(self) -> None:
        dialog = ShortcutsDialog(enabled=self.service.keyboard_shortcuts_enabled())
        self._shortcuts_dialog = dialog
        dialog.open()

    def _toggle_shortcuts(self) -> None:
        dialog = self._shortcuts_dialog
        if dialog is not None and dialog.is_open:
            dialog.close()
            return
        self._open_shortcuts()

    def _close_shortcuts(self) -> None:
        dialog = self._shortcuts_dialog
        if dialog is not None and dialog.is_open:
            dialog.close()

    def _open_in_dialog_host(self, build: Callable[[], None]) -> None:
        """Clear the shared host so at most one app dialog is open at a time."""
        self._shortcuts_dialog = None
        if self._dialog_host is not None:
            self._dialog_host.clear()
        with self._dialog_host if self._dialog_host is not None else contextlib.nullcontext():
            build()

    def _reload_view_state(self) -> dict[str, object]:
        """The minimal view state the rebuilt page needs after a language reload."""
        tracks = self.service.snapshot().tracks
        known = {track.track_id for track in tracks}
        versions = {
            track_id: key for track_id, key in self._active_key.items() if track_id in known
        }
        selected = self._selected_id if self._selected_id in known else None
        return {
            "selected": selected,
            "versions": versions,
            "focus": self._settings_opener,
        }

    def _reload_page(self, _preference: str) -> None:
        remember_view_state(self._reload_view_state(), client=self._client)
        ui.navigate.reload()

    def _restore_view_state(self, event: events.GenericEventArguments) -> None:
        """Reapply a tab's selected Track and Output versions after a reload."""
        state = event.args
        if not isinstance(state, Mapping):
            return
        tracks = self.service.snapshot().tracks
        known = {track.track_id for track in tracks}
        versions = state.get("versions")
        if isinstance(versions, Mapping):
            for track_id, key in versions.items():
                if isinstance(track_id, str) and track_id in known and isinstance(key, str) and key:
                    self._active_key[track_id] = key
        selected = state.get("selected")
        if isinstance(selected, str) and selected in known:
            self._selected_id = selected
        self._tracks.refresh()
        self._detail.refresh()
        self._sync_title()

    def _on_youtube_toggle(self) -> None:
        self._detail.refresh()
        self._recent.refresh()
        self._sync_actions()

    def _on_shortcuts_toggle(self) -> None:
        """Update the listener and redraw the transport hints in place."""
        enabled = self.service.keyboard_shortcuts_enabled()
        if self._shortcut_state is not None:
            self._shortcut_state.props(f'data-enabled="{"true" if enabled else "false"}"')
        self._detail.refresh()
        self._footer.refresh()

    # -- small state --------------------------------------------------------

    def _busy(self) -> bool:
        return self._dialog_busy or self._active_job() is not None

    def _active_job(self) -> JobView | None:
        """Prefer the running Job over one queued behind it."""
        queued: JobView | None = None
        for snapshot in self.service.jobs():
            if snapshot.state.value == "running":
                return snapshot
            if snapshot.active and (queued is None or snapshot.created_at < queued.created_at):
                queued = snapshot
        return queued

    def _active_separation_job(self, track_id: str) -> JobView | None:
        for snapshot in self.service.jobs():
            if snapshot.active and self._separation_jobs.get(snapshot.job_id) == track_id:
                return snapshot
        return None

    def _track_owns_active_job(self, track_id: str) -> bool:
        """Whether removing this Track cancels a Job it owns."""
        if self._active_separation_job(track_id) is not None:
            return True
        for snapshot in self.service.jobs():
            if not snapshot.active:
                continue
            if snapshot.kind.value == "render_pitch":
                spec = self._pitch_jobs.get(snapshot.job_id)
                if spec is not None and spec.track_id == track_id:
                    return True
            elif snapshot.kind.value == "export":
                export_spec = self._export_jobs.get(snapshot.job_id)
                if export_spec is not None and export_spec.track_id == track_id:
                    return True
            elif snapshot.kind.value == "export_batch":
                batch_spec = self._export_batches.get(snapshot.job_id)
                if batch_spec is not None and batch_spec.track_id == track_id:
                    return True
        return False

    def _separation_running(self, track: Track) -> bool:
        job = self._active_separation_job(track.track_id)
        return job is not None and job.kind.value == "separate"

    def _selected_track(self) -> Track | None:
        if self._selected_id is None:
            return None
        for track in self.service.snapshot().tracks:
            if track.track_id == self._selected_id:
                return track
        return None

    def _selected_section(self) -> Section | None:
        """The selected Track's Section for the Output version the page shows."""
        track = self._selected_track()
        if track is None:
            return None
        view = self.service.section(track.track_id, self._requested_version(track.track_id))
        if view is None:
            return None
        return Section(view.start_sample, view.end_sample)

    def _select_track(self, track_id: str) -> None:
        switching = self._selected_id != track_id
        if switching:
            self._clear_section_play()
        if switching and self._selected_id is not None:
            # Leaving a Track deletes its temporary mix; its source intent and
            # gains stay so selecting it again can restore them.
            self._suspend_mixer_for(self._selected_id)
            self.service.clear_section(self._selected_id)
        if track_id != self._loaded_track_id and self._is_playing:
            self._pause()
        if track_id != self._loaded_track_id:
            self._position_s = 0.0
            # The player outlives the selection; clear its clock so returning
            # to the old Track cannot resume where it stopped while the UI
            # shows 0:00.
            if self._player is not None:
                self._player.seek(0.0)
        self._selected_id = track_id
        if switching:
            self._resume_mixer_for(track_id)
        self._sync_title()
        self._tracks.refresh()
        self._detail.refresh()

    def _sync_actions(self) -> None:
        busy = self._busy()
        if self._add_button is not None:
            self._add_button.set_enabled(not busy)
        if self._add_hint is not None:
            if self._dialog_busy:
                hint = i18n.t("page.add_dialog_hint")
            elif busy:
                hint = i18n.t("page.add_busy_hint")
            else:
                hint = i18n.t("page.add_hint")
            self._add_hint.set_text(hint)
        youtube_on = self.service.youtube_enabled()
        if self._youtube_action is not None:
            self._youtube_action.set_visibility(youtube_on)
            self._youtube_action.set_enabled(not busy)
        if self._youtube_row is not None:
            self._youtube_row.set_busy(busy)
        if self._youtube_dialog_row is not None:
            self._youtube_dialog_row.set_busy(busy)
        if not youtube_on:
            self._close_youtube_dialog()
        if busy != self._last_busy:
            self._last_busy = busy
            self._notice_block.refresh()
            self._detail.refresh()

    def _refresh_all(self) -> None:
        self._tracks.refresh()
        self._recent.refresh()
        self._detail.refresh()
        self._footer.refresh()
        self._sync_title()
        self._sync_actions()

    def _sync_title(self) -> None:
        track = self._selected_track()
        self._set_window_title(
            i18n.t("app.window_title", app=i18n.t("app.name"), track=track.title)
            if track is not None
            else i18n.t("app.name")
        )

    def _set_window_title(self, title: str) -> None:
        """Report the title through the injected sink, or NiceGUI's page title."""
        if self.context.window_title is not None:
            self.context.window_title(title)
            return
        ui.page_title(title)

    def _recent_state(self) -> tuple[tuple[str, bool], ...]:
        return tuple(
            (entry.source_id, self.service.recent_available(entry.source_id))
            for entry in self.service.recent_files()
        )

    def _sync_recent_availability(self) -> None:
        state = self._recent_state()
        if state != self._recent_signature:
            self._recent_signature = state
            self._recent.refresh()

    def _track_status(self, track: Track) -> tuple[str, str]:
        if self._active_separation_job(track.track_id) is not None:
            return i18n.t("page.track_status_separating"), "is-run"
        failure = self._separation.failure_code(track.track_id)
        if failure is not None and failure != errors.SEPARATION_MODEL_MISSING:
            return i18n.t("page.track_status_failed"), "is-bad"
        latest = self._latest_render(track)
        latest_label = formatting.label_text(latest.label) if latest is not None else ""
        sets = self.service.separation_sets(track)
        if sets:
            stems = i18n.t("page.stems_count", count=len(sets[-1].stem_roles))
            if latest is not None:
                return (
                    i18n.t(
                        "page.track_status_stems_rendered",
                        stems=stems,
                        label=latest_label,
                    ),
                    "is-ok",
                )
            return stems, "is-ok"
        if latest is not None:
            return i18n.t("page.rendered_label", label=latest_label), ""
        return i18n.t("page.track_status_no_stems"), ""

    def _track_meta(self, track: Track, status: str) -> str:
        parts = [
            formatting.format_duration(track.duration_s),
            formatting.origin_label(track.source.origin_kind),
            status,
        ]
        return " · ".join(parts)

    def _latest_render(self, track: Track) -> PitchSet | None:
        sets = self.service.pitch_sets(track)
        return sets[-1] if sets else None

    def _track_has_playable(self, track: Track) -> bool:
        view = self.service.track_outputs(track, self._requested_version(track.track_id))
        return any(row.preview is not None for row in view.active.outputs)

    def _signal_path(self, track: Track, view: TrackOutputView) -> None:
        has_stems = view.has_separation
        latest = view.latest
        stem_count = sum(1 for row in view.versions[0].outputs if row.role in ALL_STEM_ROLES)
        with ui.element("div").classes("sf-sigpath").mark("signal-path"):
            with ui.element("span").classes("sf-chip is-done"):
                ui.icon("check", size="xs")
                ui.label(i18n.t("page.signal_source")).classes("sf-chip-label")
                ui.label(
                    i18n.t("page.signal_source_youtube")
                    if track.source.origin_kind is OriginKind.YOUTUBE
                    else i18n.t("page.signal_source_local")
                )
            ui.icon("chevron_right", size="xs")
            with (
                ui.element("span")
                .classes("sf-chip" + (" is-done" if has_stems else ""))
                .mark("signal-separation")
            ):
                if has_stems:
                    ui.icon("check", size="xs")
                else:
                    ui.element("span").classes("sf-dot")
                ui.label(i18n.t("page.signal_separation")).classes("sf-chip-label")
                ui.label(
                    i18n.t("page.stems_count", count=stem_count)
                    if has_stems
                    else i18n.t("page.signal_not_run")
                )
            ui.icon("chevron_right", size="xs")
            with (
                ui.element("span")
                .classes("sf-chip" + (" is-done" if latest is not None else ""))
                .mark("signal-pitch")
            ):
                if latest is not None:
                    ui.icon("check", size="xs")
                else:
                    ui.element("span").classes("sf-dot")
                ui.label(i18n.t("page.signal_pitch")).classes("sf-chip-label")
                ui.label(
                    i18n.t(
                        "page.rendered_label",
                        label=formatting.label_text(latest.label),
                    )
                    if latest is not None
                    else i18n.t("page.signal_not_rendered")
                )

    def _job_label(self, kind: str) -> str:
        if kind in {JobKind.IMPORT_LOCAL.value, JobKind.IMPORT_YOUTUBE.value}:
            return i18n.t("page.job.importing")
        if kind == JobKind.SEPARATE.value:
            return i18n.t("page.job.separating")
        if kind == JobKind.RENDER_PITCH.value:
            return i18n.t("page.job.rendering")
        if kind in {JobKind.EXPORT.value, JobKind.EXPORT_BATCH.value}:
            return i18n.t("page.job.exporting")
        if kind == JobKind.SAVE_ORIGINAL.value:
            return i18n.t("page.job.saving_original")
        if kind == JobKind.MODEL_INSTALL.value:
            return i18n.t("page.job.downloading_model")
        return i18n.t("page.job.working")

    def _announce_job(self, snapshot: JobView | None) -> None:
        """Move the polite region for a Job start or stage change, never a tick."""
        label = self._job_label(snapshot.kind.value) if snapshot is not None else ""
        text = self._job_announcer.observe(snapshot, label=label)
        if text is not None and self._job_status is not None:
            self._job_status.set_text(text)


def _dispatch_drop(event: NativeEventArguments) -> None:
    target = _drop_target
    if target is None:
        return
    files = event.args.get("files", ()) if isinstance(event.args, Mapping) else ()
    if isinstance(files, (list, tuple)):
        target.handle_drop(files)
