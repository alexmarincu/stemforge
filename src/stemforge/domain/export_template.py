"""Pure Export filename template parsing and rendering.

A template is literal text, lower-case tokens, and optional ``[...]`` groups. A
group renders only when every token inside it is non-empty. ``{{``/``}}`` and
``[[``/``]]`` escape literal braces and brackets. Parsing rejects an empty
template, an unknown token, and an unmatched brace or bracket before any name is
rendered. This module never touches the filesystem and never sanitizes a name:
callers supply already-resolved token values and sanitize the rendered text.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from functools import lru_cache
from typing import Final

__all__ = [
    "DEFAULT_EXPORT_FILENAME_TEMPLATE",
    "EXPORT_FILENAME_TOKENS",
    "ExportFilenameContext",
    "ExportFilenameTemplate",
    "ExportFilenameTemplateError",
    "ExportFilenameTemplateErrorReason",
    "parse_export_filename_template",
]

DEFAULT_EXPORT_FILENAME_TEMPLATE: Final = "{track}[ - {output}][ {pitch}][ {speed}][ {section}]"
EXPORT_FILENAME_TOKENS: Final[frozenset[str]] = frozenset(
    {"track", "output", "version", "pitch", "speed", "section"}
)


class ExportFilenameTemplateErrorReason(StrEnum):
    """The stable validation reasons the UI catalogue maps to copy."""

    EMPTY = "empty"
    UNKNOWN_TOKEN = "unknown_token"
    UNMATCHED_BRACE = "unmatched_brace"
    UNMATCHED_BRACKET = "unmatched_bracket"


class ExportFilenameTemplateError(ValueError):
    """A template is empty, names an unknown token, or has unmatched delimiters.

    ``reason`` is the stable domain reason. ``token`` names the rejected token
    for ``unknown_token``; delimiter errors carry ``None``.
    """

    def __init__(
        self,
        message: str,
        *,
        template: str,
        reason: ExportFilenameTemplateErrorReason,
        token: str | None = None,
        position: int | None = None,
    ) -> None:
        self.template = template
        self.reason = reason
        self.token = token
        self.position = position
        location = "" if position is None else f" at character {position}"
        super().__init__(f"{message}{location}: {template!r}")


@dataclass(frozen=True, slots=True)
class ExportFilenameContext:
    """The pre-rendered token values one template render inserts."""

    track: str
    output: str = ""
    version: str = ""
    pitch: str = ""
    speed: str = ""
    section: str = ""

    def value(self, token: str) -> str:
        """The value for one validated token name."""
        match token:
            case "track":
                return self.track
            case "output":
                return self.output
            case "version":
                return self.version
            case "pitch":
                return self.pitch
            case "speed":
                return self.speed
            case "section":
                return self.section
            case _:
                raise KeyError(token)


@dataclass(frozen=True, slots=True)
class _Literal:
    text: str


@dataclass(frozen=True, slots=True)
class _Token:
    name: str


@dataclass(frozen=True, slots=True)
class _Group:
    parts: tuple[_Part, ...]


type _Part = _Literal | _Token | _Group


@dataclass(frozen=True, slots=True)
class ExportFilenameTemplate:
    """One validated template that can render many names."""

    template: str
    _parts: tuple[_Part, ...]

    @classmethod
    def parse(cls, template: str) -> ExportFilenameTemplate:
        """Validate ``template`` and compile it for rendering."""
        return cls(template=template, _parts=_Parser(template).parse())

    def render(self, context: ExportFilenameContext) -> str:
        """Render every active literal, token, and group from ``context``."""
        return "".join(_render_part(part, context) for part in self._parts)


@lru_cache(maxsize=64)
def parse_export_filename_template(template: str) -> ExportFilenameTemplate:
    """Return the compiled form of ``template``, reusing a previous parse."""
    return ExportFilenameTemplate.parse(template)


class _Parser:
    """One grammar pass; a nested group is the same rule inside ``[...]``."""

    def __init__(self, template: str) -> None:
        self.template = template

    def parse(self) -> tuple[_Part, ...]:
        if not self.template:
            raise ExportFilenameTemplateError(
                "the Export filename template is empty",
                template=self.template,
                reason=ExportFilenameTemplateErrorReason.EMPTY,
            )
        parts, index = self._parts(start=0, in_group=False)
        if index != len(self.template):
            raise ExportFilenameTemplateError(
                "unmatched closing delimiter",
                template=self.template,
                reason=ExportFilenameTemplateErrorReason.UNMATCHED_BRACKET,
                position=index,
            )
        return tuple(parts)

    def _parts(self, *, start: int, in_group: bool) -> tuple[list[_Part], int]:
        parts: list[_Part] = []
        literal: list[str] = []

        def flush() -> None:
            if literal:
                parts.append(_Literal("".join(literal)))
                literal.clear()

        index = start
        while index < len(self.template):
            if self.template.startswith("{{", index):
                literal.append("{")
                index += 2
            elif self.template.startswith("}}", index):
                literal.append("}")
                index += 2
            elif self.template.startswith("[[", index):
                literal.append("[")
                index += 2
            elif self.template.startswith("]]", index):
                literal.append("]")
                index += 2
            elif self.template[index] == "{":
                name, index = self._token(index)
                flush()
                parts.append(_Token(name))
            elif self.template[index] == "}":
                raise ExportFilenameTemplateError(
                    "unmatched closing brace",
                    template=self.template,
                    reason=ExportFilenameTemplateErrorReason.UNMATCHED_BRACE,
                    position=index,
                )
            elif self.template[index] == "[":
                flush()
                group, index = self._parts(start=index + 1, in_group=True)
                parts.append(_Group(tuple(group)))
            elif self.template[index] == "]":
                if not in_group:
                    raise ExportFilenameTemplateError(
                        "unmatched closing bracket",
                        template=self.template,
                        reason=ExportFilenameTemplateErrorReason.UNMATCHED_BRACKET,
                        position=index,
                    )
                flush()
                return parts, index + 1
            else:
                literal.append(self.template[index])
                index += 1

        if in_group:
            raise ExportFilenameTemplateError(
                "unmatched opening bracket",
                template=self.template,
                reason=ExportFilenameTemplateErrorReason.UNMATCHED_BRACKET,
                position=start - 1,
            )
        flush()
        return parts, index

    def _token(self, start: int) -> tuple[str, int]:
        end = self.template.find("}", start + 1)
        if end < 0:
            raise ExportFilenameTemplateError(
                "unmatched opening brace",
                template=self.template,
                reason=ExportFilenameTemplateErrorReason.UNMATCHED_BRACE,
                position=start,
            )
        name = self.template[start + 1 : end]
        if name not in EXPORT_FILENAME_TOKENS:
            raise ExportFilenameTemplateError(
                f"unknown token {{{name}}}",
                template=self.template,
                reason=ExportFilenameTemplateErrorReason.UNKNOWN_TOKEN,
                token=name,
                position=start,
            )
        return name, end + 1


def _render_part(part: _Part, context: ExportFilenameContext) -> str:
    if isinstance(part, _Literal):
        return part.text
    if isinstance(part, _Token):
        return context.value(part.name)
    if not _group_active(part, context):
        return ""
    return "".join(_render_part(child, context) for child in part.parts)


def _group_active(group: _Group, context: ExportFilenameContext) -> bool:
    for part in group.parts:
        if isinstance(part, _Token) and not context.value(part.name):
            return False
        if isinstance(part, _Group) and not _group_active(part, context):
            return False
    return True
