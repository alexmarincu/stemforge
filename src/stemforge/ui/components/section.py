"""The transport's Section row: in, out, length, Play Section, Clear, and Export.

The row owns only draft text and focus state. The page supplies the Section
value and receives commits, so a typed field never reaches the application or
starts work on its own. No Section means empty fields, an em-dash length, ghost
handles on the Waveform, and disabled Play Section, Clear, and Export Section.

Play Section and Export Section are enabled only when a Section is committed and
neither field is mid-edit. Play Section also needs a playable transport source;
Export Section needs a selected dry output and no Job running. A field mid-edit
sets ``data-section-ready=false`` so work started from the row cannot read an
uncommitted boundary.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from nicegui import ui

from stemforge import i18n
from stemforge.domain.section import SectionEdge
from stemforge.ui import formatting

if TYPE_CHECKING:
    from stemforge.application import SectionView

CommitCallback = Callable[[SectionEdge, str], None]
StepCallback = Callable[[SectionEdge, str, bool, str], None]
ClearCallback = Callable[[], None]
PlayCallback = Callable[[], None]

_KEYS = "['ArrowLeft','ArrowRight','ArrowUp','ArrowDown','Home','End']"
# NiceGUI evals this string in the browser; it is data, not Python, so the
# double braces keep the arrow function's own braces instead of formatting them.
FIELD_KEYDOWN_JS = (
    f"(e) => {{ if ({_KEYS}.includes(e.key)) "
    "{ e.preventDefault(); "
    "emit({key: e.key, shift: e.shiftKey, text: e.target.value}); } }"
)


class SectionRow:
    """The Section controls for the selected Track's active Output version."""

    def __init__(self) -> None:
        self._editing: SectionEdge | None = None
        self._draft: str | None = None
        self._identity: tuple[str, str] | None = None
        self._section: SectionView | None = None
        self._row: ui.element | None = None
        self._inputs: dict[SectionEdge, ui.element] = {}
        self._length: ui.label | None = None
        self._play: ui.button | None = None
        self._clear: ui.button | None = None
        self._export: ui.button | None = None
        self._can_play = False
        self._on_play: PlayCallback | None = None
        self._can_export = False
        self._on_export: Callable[[], None] | None = None

    @property
    def editing(self) -> SectionEdge | None:
        """The field currently mid-edit, or ``None`` when both are committed."""
        return self._editing

    @property
    def has_section(self) -> bool:
        """Whether the row currently shows a Section."""
        return self._section is not None

    def set_section(self, section: SectionView | None) -> None:
        """Reflect a committed Section without rebuilding the transport.

        A refresh would drop keyboard focus from the field or handle the user is
        stepping, so a valid change updates the existing controls in place. The
        field being edited keeps its draft instead of being overwritten.
        """
        self._section = section
        for edge, field in self._inputs.items():
            if self._editing is edge and self._draft is not None:
                continue
            if section is None:
                value = ""
            elif edge is SectionEdge.IN:
                value = formatting.format_section_time(section.start_s)
            else:
                value = formatting.format_section_time(section.end_s)
            field.props(f'value="{value}"')
        if self._length is not None:
            self._length.set_text(
                formatting.format_section_time(None if section is None else section.length_s)
            )
        if self._clear is not None:
            self._clear.set_enabled(section is not None)
        self._set_ready()

    def cancel_edit(self) -> None:
        """Drop a draft without committing it, as Clear does."""
        self._editing = None
        self._draft = None
        if self._row is not None:
            self._row.classes(remove="is-editing")
        self._set_ready()

    def _set_ready(self) -> None:
        if self._row is not None:
            ready = self._editing is None and self._section is not None
            self._row.props(f'data-section-ready="{"true" if ready else "false"}"')
        if self._play is not None:
            self._play.set_enabled(
                self._can_play and self._editing is None and self._section is not None
            )
        if self._export is not None:
            self._export.set_enabled(
                self._can_export and self._editing is None and self._section is not None
            )

    def build(
        self,
        track_id: str,
        version_key: str,
        *,
        section: SectionView | None,
        on_commit: CommitCallback,
        on_step: StepCallback,
        on_clear: ClearCallback,
        on_play: PlayCallback | None = None,
        can_play: bool = False,
        on_export: Callable[[], None] | None = None,
        can_export: bool = False,
    ) -> None:
        """Render one row; a new Track or version drops an abandoned draft.

        ``can_play`` says the transport has a playable source now; ``can_export``
        says this version has a selected dry output and no Job is running. The
        row still requires a committed Section and no mid-edit field before it
        enables Play Section or Export Section.
        """
        identity = (track_id, version_key)
        if identity != self._identity:
            self._identity = identity
            self._editing = None
            self._draft = None
        self._section = section
        self._can_play = can_play
        self._on_play = on_play
        self._can_export = can_export
        self._on_export = on_export
        ready = section is not None and self._editing is None
        classes = "sf-section-row"
        if self._editing is not None:
            classes += " is-editing"
        self._inputs = {}
        with (
            ui.element("div")
            .classes(classes)
            .props(
                f'role=group aria-label="{i18n.t("page.section_aria_label")}" '
                f'data-section-ready="{"true" if ready else "false"}"'
            )
            .mark("section-row")
        ) as row:
            self._row = row
            ui.label(i18n.t("page.section_title")).classes("sf-section-title").mark("section-title")
            self._field(
                SectionEdge.IN,
                section,
                on_commit,
                on_step,
            )
            self._field(
                SectionEdge.OUT,
                section,
                on_commit,
                on_step,
            )
            with ui.element("div").classes("sf-section-length"):
                ui.label(i18n.t("page.section_length")).classes("sf-section-label").mark(
                    "section-length-label"
                )
                self._length = ui.label(
                    formatting.format_section_time(None if section is None else section.length_s)
                ).classes("sf-section-value")
                self._length.mark("section-length")
            play = (
                ui.button(
                    i18n.t("page.section_play"),
                    on_click=lambda _=None: self._play_click(),
                    color=None,
                )
                .props("flat dense no-caps")
                .classes("sf-control sf-section-play")
                .tooltip(i18n.t("page.section_play_tooltip"))
                .mark("section-play")
            )
            self._play = play
            clear = (
                ui.button(
                    i18n.t("page.section_clear"),
                    on_click=lambda _=None: on_clear(),
                    color=None,
                )
                .props(f'flat dense no-caps aria-label="{i18n.t("page.section_clear_aria_label")}"')
                .classes("sf-control sf-section-clear")
                .mark("section-clear")
            )
            self._clear = clear
            clear.set_enabled(section is not None)
            export = (
                ui.button(
                    i18n.t("page.section_export"),
                    on_click=lambda _=None: self._export_click(),
                    color=None,
                )
                .props("flat dense no-caps")
                .classes("sf-control sf-section-export")
                .mark("section-export")
            )
            self._export = export
            self._set_ready()

    def _field(
        self,
        edge: SectionEdge,
        section: SectionView | None,
        on_commit: CommitCallback,
        on_step: StepCallback,
    ) -> None:
        if section is None:
            value = ""
        elif edge is SectionEdge.IN:
            value = formatting.format_section_time(section.start_s)
        else:
            value = formatting.format_section_time(section.end_s)
        if self._editing is edge and self._draft is not None:
            value = self._draft
        label = i18n.t(
            "page.section_in_aria_label"
            if edge is SectionEdge.IN
            else "page.section_out_aria_label"
        )
        visible = i18n.t("page.section_in" if edge is SectionEdge.IN else "page.section_out")
        with ui.element("div").classes("sf-section-field"):
            ui.label(visible).classes("sf-section-label").mark(f"section-label-{edge.value}")
            field = (
                ui.element("input")
                .props(
                    "type=text inputmode=decimal autocomplete=off spellcheck=false "
                    f'placeholder="{i18n.t("page.section_time_hint")}" '
                    f'aria-label="{label}" ' + (f'value="{value}" ' if value else "")
                )
                .classes("sf-section-input")
                .mark(f"section-{edge.value}")
            )
            self._inputs[edge] = field
            field.on(
                "focus",
                lambda _=None, item=edge: self._focus(item),
                js_handler="() => emit(true)",
            )
            field.on(
                "input",
                lambda event, item=edge: self._type(item, event.args),
                js_handler="(e) => emit(e.target.value)",
            )
            field.on(
                "blur",
                lambda _=None, item=edge: self._blur(item),
                js_handler="() => emit(true)",
            )
            field.on(
                "change",
                lambda event, item=edge: self._commit(item, event.args, on_commit),
                js_handler="(e) => emit(e.target.value)",
            )
            field.on(
                "keydown",
                lambda event, item=edge: self._step(item, event.args, on_step),
                js_handler=FIELD_KEYDOWN_JS,
            )

    def _play_click(self) -> None:
        if (
            self._on_play is not None
            and self._can_play
            and self._editing is None
            and self._section is not None
        ):
            self._on_play()

    def _export_click(self) -> None:
        if (
            self._on_export is not None
            and self._can_export
            and self._editing is None
            and self._section is not None
        ):
            self._on_export()

    def _focus(self, edge: SectionEdge) -> None:
        if self._editing is edge:
            return
        self._editing = edge
        self._draft = None
        self._set_editing(True)

    def _type(self, edge: SectionEdge, text: object) -> None:
        """Keep the live text for a rebuild without committing it or starting work."""
        if self._editing is edge and isinstance(text, str):
            self._draft = text

    def _blur(self, edge: SectionEdge) -> None:
        if self._editing is not edge:
            return
        self._editing = None
        self._draft = None
        self._set_editing(False)

    def _commit(
        self,
        edge: SectionEdge,
        text: object,
        on_commit: CommitCallback,
    ) -> None:
        value = text if isinstance(text, str) else ""
        self._editing = None
        self._draft = None
        self._set_editing(False)
        on_commit(edge, value)

    def _step(
        self,
        edge: SectionEdge,
        args: object,
        on_step: StepCallback,
    ) -> None:
        if not isinstance(args, dict):
            return
        key = args.get("key")
        if not isinstance(key, str):
            return
        text = args.get("text")
        self._editing = None
        self._draft = None
        self._set_editing(False)
        on_step(edge, key, bool(args.get("shift")), text if isinstance(text, str) else "")

    def _set_editing(self, editing: bool) -> None:
        if self._row is not None:
            if editing:
                self._row.classes(add="is-editing")
            else:
                self._row.classes(remove="is-editing")
            self._set_ready()
