"""Shared queries for visible Export and Section controls in headless UI suites.

Tolerant helpers return ``None`` while a refresh leaves no single matching
element, so wait predicates can poll them without aborting on a transient tree.
"""

from __future__ import annotations

from warblekit.engines.media import ExportFormat


def maybe_only(user, marker: str):
    try:
        elements = list(user.find(marker=marker).elements)
    except AssertionError:
        return None
    return elements[0] if len(elements) == 1 else None


def is_enabled_if_present(user, marker: str) -> bool | None:
    """Whether the single visible element is enabled, or ``None`` when absent."""
    element = maybe_only(user, marker)
    if element is None:
        return None
    if hasattr(element, "enabled"):
        return bool(element.enabled)
    return "disabled" not in element.props


def normalize_state(user) -> tuple[object, str] | None:
    checkbox = maybe_only(user, "export-normalize")
    if checkbox is None:
        return None
    return checkbox.value, checkbox.text


def default_name(user) -> str | None:
    label = maybe_only(user, "export-default-name")
    return None if label is None else label.text


def format_is_active(user, fmt: ExportFormat) -> bool:
    row = maybe_only(user, f"export-format-{fmt.value}")
    return row is not None and "is-active" in row.classes


def section_values(user) -> tuple[str, str, str] | None:
    start = maybe_only(user, "section-in")
    end = maybe_only(user, "section-out")
    length = maybe_only(user, "section-length")
    if start is None or end is None or length is None:
        return None
    return (
        str(start.props.get("value", "")),
        str(end.props.get("value", "")),
        length.text,
    )


def section_state(user) -> tuple[str, str, str]:
    values = section_values(user)
    assert values is not None, "expected the Section controls to be visible"
    return values
