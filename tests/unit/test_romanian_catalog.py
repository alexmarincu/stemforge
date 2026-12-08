"""The Romanian catalogue is complete, structurally sound, and on-vocabulary."""

from __future__ import annotations

import copy
import json
from collections.abc import Iterator, Mapping
from pathlib import Path
from string import Formatter

import pytest

from stemforge import errors, i18n
from stemforge.domain import display, progress
from stemforge.domain.roles import ALL_STEM_ROLES, INSTRUMENTAL_ROLE
from stemforge.ui import formatting, shortcuts

pytestmark = pytest.mark.unit

CATALOG_DIR = Path(__file__).resolve().parents[2] / "src" / "stemforge" / "i18n" / "catalogs"
ENGLISH = json.loads((CATALOG_DIR / "en.json").read_text(encoding="utf-8"))
ROMANIAN = json.loads((CATALOG_DIR / "ro.json").read_text(encoding="utf-8"))

COMMA_BELOW = frozenset("șȘțȚ")


def _fields(value: object) -> set[str]:
    texts = [value] if isinstance(value, str) else list(value.values())
    names: set[str] = set()
    for text in texts:
        assert isinstance(text, str)
        for _, name, _, _ in Formatter().parse(text):
            if name is not None:
                names.add(name)
    return names


def _samples(names: set[str]) -> dict[str, object]:
    return {name: 2 if name == "count" else f"<{name}>" for name in names}


def _roman_translator() -> i18n.Translator:
    translator = i18n.Translator()
    assert translator.set_language("ro", system_locale="ro_RO.UTF-8") == "ro"
    return translator


def _values(payload: Mapping[str, object]) -> Iterator[tuple[str, str]]:
    for key, value in payload.items():
        if isinstance(value, str):
            yield key, value
        else:
            assert isinstance(value, Mapping)
            for form, text in value.items():
                assert isinstance(text, str)
                yield f"{key}.{form}", text


def test_every_english_key_has_a_romanian_key_and_no_romanian_key_is_orphaned() -> None:
    assert set(ROMANIAN) == set(ENGLISH)


def test_romanian_placeholders_match_english_per_key() -> None:
    for key, value in ENGLISH.items():
        assert _fields(value) == _fields(ROMANIAN[key]), key


def test_no_placeholder_is_positional() -> None:
    for key, text in (*_values(ENGLISH), *_values(ROMANIAN)):
        for _, name, _, _ in Formatter().parse(text):
            if name is None:
                continue
            assert name, key
            assert not name.isdigit(), (key, name)


def test_plural_maps_carry_exactly_the_locale_forms() -> None:
    romanian_forms = set(i18n.locale_info("ro").plural_forms)
    english_forms = set(i18n.locale_info("en").plural_forms)

    for key, value in ROMANIAN.items():
        assert isinstance(value, dict) == isinstance(ENGLISH[key], dict), key
        if not isinstance(value, dict):
            continue
        assert set(value) == romanian_forms, key
        assert set(ENGLISH[key]) == english_forms, key
        assert "count" in _fields(value), key


def test_every_count_string_accepts_an_integer_count() -> None:
    translator = _roman_translator()

    for key, value in ROMANIAN.items():
        names = _fields(value)
        if isinstance(value, dict) or "count" in names:
            assert "count" in names, key
            rendered = translator.t(key, **_samples(names))
            assert "{" not in rendered, key


def test_the_romanian_plural_forms_are_correct_for_the_cldr_boundaries() -> None:
    translator = _roman_translator()
    expected = {
        0: "0 fișiere",
        1: "1 fișier",
        2: "2 fișiere",
        19: "19 fișiere",
        20: "20 de fișiere",
        101: "101 fișiere",
        120: "120 de fișiere",
    }

    assert {
        count: translator.t("settings.file_count", count=count) for count in expected
    } == expected
    assert translator.t("export.batch.confirm", count=1) == "Exportă 1 fișier"
    assert translator.t("export.batch.confirm", count=2) == "Exportă 2 fișiere"
    assert translator.t("export.batch.confirm", count=20) == "Exportă 20 de fișiere"


def test_every_error_code_and_reason_resolves_in_romanian(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    translator = _roman_translator()
    monkeypatch.setattr(formatting, "i18n", translator)

    for code in errors.ALL_CODES:
        rendered = formatting.copy_for(code)
        assert rendered.headline == ROMANIAN[f"error.{code}.headline"], code
        assert rendered.action == ROMANIAN[f"error.{code}.action"], code
        assert not rendered.headline.startswith("error."), code

    for code, reason in formatting.REASON_VARIANTS:
        rendered = formatting.copy_for(code, reason)
        prefix = f"error.{code}.reason.{reason}"
        assert rendered.headline == ROMANIAN[f"{prefix}.headline"], (code, reason)
        assert rendered.action == ROMANIAN[f"{prefix}.action"], (code, reason)


def test_static_romanian_error_headlines_keep_the_layout_cap() -> None:
    headlines = {
        key: value
        for key, value in ROMANIAN.items()
        if key.startswith("error.") and key.endswith(".headline") and isinstance(value, str)
    }

    assert headlines
    for key, headline in headlines.items():
        assert len(headline) <= formatting.MAX_HEADLINE_LENGTH, key
        assert "\n" not in headline, key
        assert not any(code in headline for code in errors.ALL_CODES), key


def test_dynamic_romanian_error_sentences_fit_the_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    translator = _roman_translator()
    monkeypatch.setattr(formatting, "i18n", translator)
    long_folder = "x" * 28
    long_path = "/" + "y" * 59

    cases = (
        formatting.copy_for(errors.IMPORT_TOO_LONG, context={"duration_s": 1800}),
        formatting.copy_for(errors.IMPORT_YOUTUBE_TOO_LONG, context={"duration_s": 900}),
        formatting.copy_for(errors.EXPORT_WRITE_FAILED, context={"path": long_folder}),
        formatting.copy_for(
            errors.STORAGE_DISK_FULL,
            "export",
            context={"path": long_folder, "required": 999_000_000},
        ),
        formatting.copy_for(
            errors.STORAGE_DISK_FULL,
            context={"required": 999_000_000, "free": 1_000_000},
        ),
        formatting.copy_for(errors.STORAGE_PERMISSION_DENIED, context={"path": long_path}),
    )

    for rendered in cases:
        assert 0 < len(rendered.headline) <= formatting.MAX_HEADLINE_LENGTH, rendered
        assert not rendered.headline.startswith("error."), rendered


def test_an_overlong_dynamic_row_falls_back_to_the_romanian_base(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = copy.deepcopy(ROMANIAN)
    payload["error.export.write_failed.folder.headline"] = "X" * 90 + " {folder}"
    (tmp_path / "en.json").write_text(json.dumps(ENGLISH, ensure_ascii=False), encoding="utf-8")
    (tmp_path / "ro.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    translator = i18n.Translator(catalog_dir=tmp_path)
    assert translator.set_language("ro") == "ro"
    monkeypatch.setattr(formatting, "i18n", translator)

    rendered = formatting.copy_for(errors.EXPORT_WRITE_FAILED, context={"path": "Music"})

    assert rendered.headline == ROMANIAN["error.export.write_failed.headline"]
    assert rendered.action == ROMANIAN["error.export.write_failed.action"]


def test_the_unknown_code_falls_back_to_the_romanian_internal_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    translator = _roman_translator()
    monkeypatch.setattr(formatting, "i18n", translator)

    fallback = formatting.copy_for("a.code.from.a.newer.worker")

    assert fallback == formatting.copy_for(errors.INTERNAL_UNEXPECTED)
    assert fallback.headline == ROMANIAN["error.internal.unexpected.headline"]


def test_the_render_pair_templates_compose_in_romanian() -> None:
    translator = _roman_translator()

    assert translator.t("output.shifted_master") == "Master"
    assert translator.t("pitch.render.shift_speed", semitones="+3", speed="90%") == "+3 · 90%"
    assert translator.t("pitch.render.speed", speed="90%") == "90%"
    assert translator.t("pitch.render.speed_master", speed="90%") == "90% master"
    assert translator.t("pitch.render.speed_stems", speed="90%") == "90% stemuri"
    assert (
        translator.t("pitch.render.shift_speed_master", semitones="+3", speed="90%")
        == "+3 · 90% master"
    )
    assert (
        translator.t("pitch.render.shift_speed_stems", semitones="+3", speed="90%")
        == "+3 · 90% stemuri"
    )


def test_the_ab_reason_renders_in_romanian() -> None:
    translator = _roman_translator()

    assert translator.t("page.ab_needs_100_speed") == (
        "A/B necesită un set de randare la viteză 100%."
    )


def test_the_ab_fallback_names_the_100_speed_render() -> None:
    translator = _roman_translator()

    assert translator.t("page.ab_render_fallback") == "Randare 100%"


def test_the_shortcut_copy_uses_the_approved_romanian_terms(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    translator = _roman_translator()
    monkeypatch.setattr(shortcuts, "i18n", translator)

    assert translator.t("settings.keyboard_shortcuts_label") == "Scurtături de tastatură"
    assert translator.t("settings.keyboard_shortcuts_hint") == (
        "Spațiu pornește și pune pe pauză; săgețile derulează; A și B schimbă părțile."
    )
    assert shortcuts.hint_text(shortcuts.PLAY_PAUSE) == "Redare/Pauză (Spațiu)"
    assert shortcuts.hint_text(shortcuts.AB_RENDER) == "Partea de randare 100% (B)"
    assert shortcuts.hint_text(shortcuts.MUTE) == "Mut Stem-ul selectat (M)"
    assert shortcuts.hint_text(shortcuts.SOLO) == "Solo Stem-ul selectat (S)"
    assert shortcuts.hint_text(shortcuts.SHOW_SHORTCUTS) == "Scurtături de tastatură (?)"
    assert shortcuts.aria_keyshortcuts(shortcuts.SEEK) == "ArrowLeft ArrowRight"
    assert shortcuts.display_caps(shortcuts.PLAY_OUTPUT) == ("1–9",)  # noqa: RUF001
    assert shortcuts.display_caps(shortcuts.PLAY_PAUSE) == ("Spațiu",)
    assert shortcuts.display_caps(shortcuts.SEEK_FINE) == ("Shift+←", "Shift+→")
    assert shortcuts.display_caps(shortcuts.SHOW_SHORTCUTS) == ("?",)
    assert translator.t("shortcut.title") == "Scurtături de tastatură"
    assert translator.t("shortcut.group.transport") == "Transport"
    assert translator.t("shortcut.group.outputs") == "Rezultate"
    assert translator.t("shortcut.group.mixer") == "Mixer"
    assert translator.t("shortcut.group.help") == "Ajutor"
    assert translator.t("shortcut.off_note") == (
        "Scurtăturile de tastatură sunt oprite. Pornește-le din Setări → Comportament."
    )


def test_the_mixer_controls_name_the_stem_and_the_action_in_romanian(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    translator = _roman_translator()
    monkeypatch.setattr(formatting, "i18n", translator)

    assert translator.t("page.mixer_title") == "Mixer"
    assert translator.t("page.mixer_toggle") == "Mixer"
    assert translator.t("page.mixer_updating") == "Se actualizează"
    assert translator.t("page.mixer_clipping") == "Saturație"
    assert translator.t("page.mixer_reset") == "Resetează"
    assert translator.t("page.mixer_mute", stem=formatting.role_label("vocals")) == "Mut Voci"
    assert translator.t("page.mixer_solo", stem=formatting.role_label("drums")) == "Solo Tobe"
    assert (
        translator.t("page.mixer_gain", stem=formatting.role_label("bass"))
        == "Câștig Mixer pentru Bas"
    )
    assert translator.t("page.mixer_gain_value", db="\u22126.0") == "\u22126.0 dB"


def test_the_mixdown_copy_uses_the_approved_romanian_terms(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    translator = _roman_translator()
    monkeypatch.setattr(formatting, "i18n", translator)

    assert translator.t("export.mixdown.title") == "Export mixdown"
    assert translator.t("page.mixer_export_mixdown") == "Export mixdown"
    assert translator.t("export.mixdown.balance") == "Echilibrul Mixer"
    assert translator.t("export.mixdown.version") == "Versiunea rezultatului"
    assert translator.t("export.mixdown.nothing_audible") == "Nimic nu este audibil"
    assert translator.t("export.mixdown.muted") == "Mut"
    assert translator.t("export.mixdown.soloed") == "Solo"
    assert translator.t("export.mixdown.muted_by_solo") == "Mut din cauza Solo"
    assert translator.t("export.mixdown.label") == "Mixdown"
    assert translator.t("page.mixer_clipping") == "Saturație"
    clipping = translator.t("export.mixdown.clipping").lower()
    assert "limitat" not in clipping
    assert "limitare" not in clipping
    assert "ultima sumă măsurată" in clipping
    assert "saturat" in clipping


def test_the_section_controls_use_the_approved_romanian_terms(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    translator = _roman_translator()
    monkeypatch.setattr(formatting, "i18n", translator)

    assert translator.t("page.section_title") == "Secțiune"
    assert translator.t("page.section_in") == "Început"
    assert translator.t("page.section_out") == "Sfârșit"
    assert translator.t("page.section_length") == "Durată"
    assert translator.t("page.section_clear") == "Șterge"
    assert translator.t("page.section_clear_aria_label") == "Șterge secțiunea"
    assert translator.t("page.section_export") == "Export secțiune"
    assert translator.t("page.section_in_handle_aria_label") == ("Mâner pentru începutul secțiunii")
    assert translator.t("page.section_out_handle_aria_label") == (
        "Mâner pentru sfârșitul secțiunii"
    )
    assert translator.t("page.section_unset") == "Nesetat"
    assert translator.t("export.section.title") == "Export secțiune"
    assert translator.t("export.section.scope_this") == "Acest rezultat"
    assert translator.t("export.section.scope_all") == "Toate rezultatele din această versiune"


def test_the_speed_note_matches_the_product_wording() -> None:
    translator = _roman_translator()

    assert translator.t("pitch.tempo_note") == (
        "Viteza păstrează înălțimea; transpunerea păstrează durata "
        "(Rubber Band R3 + formant). Randările nu modifică originalul."
    )


def test_every_job_and_display_code_resolves_in_romanian() -> None:
    translator = _roman_translator()
    codes = (
        set(progress.STAGE_CODES)
        | set(progress.DETAIL_CODES)
        | set(display.DISPLAY_CODES)
        | {display.role_label_key(role) for role in (*ALL_STEM_ROLES, INSTRUMENTAL_ROLE)}
    )

    for code in codes:
        assert code in ROMANIAN, code
        rendered = translator.t(code, **_samples(_fields(ROMANIAN[code])))
        assert rendered, code
        assert "{" not in rendered, code


def test_the_romanian_catalog_uses_comma_below_diacritics() -> None:
    text = "".join(value for _, value in _values(ROMANIAN))

    assert set(text) & COMMA_BELOW
