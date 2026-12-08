"""Tests for src.core.strings — the user-facing message catalogue.

The parity tests matter most: a key added to one language and forgotten in
the other would silently fall back mid-conversation, and the placeholder
test catches a rename that would drop a value out of a message.
"""
from __future__ import annotations

import re

import pytest

from src.core.strings import (
    DEFAULT_LANGUAGE,
    STRINGS,
    SUPPORTED_LANGUAGES,
    get_language,
    set_language,
    t,
)

_PLACEHOLDER_RE = re.compile(r"\{(\w+)\}")


@pytest.fixture(autouse=True)
def _reset_language():
    """Language is process-wide state; never leak it between tests."""
    original = get_language()
    yield
    set_language(original)


def test_default_language_is_english() -> None:
    assert DEFAULT_LANGUAGE == "en"
    assert get_language() == "en"


def test_every_supported_language_has_a_catalogue() -> None:
    assert set(STRINGS) == set(SUPPORTED_LANGUAGES)


@pytest.mark.parametrize("lang", [l for l in SUPPORTED_LANGUAGES if l != DEFAULT_LANGUAGE])
def test_catalogues_have_identical_keys(lang: str) -> None:
    """A key present in one language but not the other silently falls back."""
    english = set(STRINGS[DEFAULT_LANGUAGE])
    other = set(STRINGS[lang])
    assert english == other, (
        f"key drift between '{DEFAULT_LANGUAGE}' and '{lang}': "
        f"missing from {lang}: {sorted(english - other)}; "
        f"missing from {DEFAULT_LANGUAGE}: {sorted(other - english)}"
    )


@pytest.mark.parametrize("lang", [l for l in SUPPORTED_LANGUAGES if l != DEFAULT_LANGUAGE])
def test_placeholders_match_across_languages(lang: str) -> None:
    """A translation must interpolate the same values as the original."""
    mismatches = []
    for key, english in STRINGS[DEFAULT_LANGUAGE].items():
        translated = STRINGS[lang][key]
        if set(_PLACEHOLDER_RE.findall(english)) != set(_PLACEHOLDER_RE.findall(translated)):
            mismatches.append(key)
    assert not mismatches, f"placeholder drift in {lang}: {mismatches}"


def test_english_catalogue_has_no_cyrillic() -> None:
    """Guards the actual regression: Russian leaking into the English UI."""
    cyrillic = re.compile(r"[А-Яа-яЁё]")
    offenders = [k for k, v in STRINGS["en"].items() if cyrillic.search(v)]
    assert not offenders, f"Cyrillic in English catalogue: {offenders}"


def test_t_returns_english_by_default() -> None:
    assert t("thinking") == "🔄 Thinking..."


def test_t_honours_the_selected_language() -> None:
    set_language("ru")
    assert t("thinking") == "🔄 Думаю..."


def test_t_interpolates_params() -> None:
    assert t("toast_model", value="gemini-3.7-flash") == "Model: gemini-3.7-flash"


def test_t_falls_back_to_english_for_a_missing_translation(monkeypatch) -> None:
    monkeypatch.setitem(STRINGS, "ru", {**STRINGS["ru"]})
    STRINGS["ru"].pop("thinking")
    set_language("ru")
    assert t("thinking") == "🔄 Thinking..."


def test_t_returns_the_key_for_an_unknown_string() -> None:
    """A typo should be visible, not raise mid-turn."""
    assert t("no_such_key_exists") == "no_such_key_exists"


def test_t_survives_a_missing_param() -> None:
    """A wrong call site must not crash a turn."""
    assert "{" in t("toast_model") or t("toast_model")


def test_unknown_language_falls_back_to_default() -> None:
    set_language("klingon")
    assert get_language() == DEFAULT_LANGUAGE
    assert t("thinking") == "🔄 Thinking..."


def test_prompt_directive_steers_english_by_default() -> None:
    """The bug report: agy replied in Russian because every prompt said to."""
    assert "English" in t("prompt_language_directive")
    set_language("ru")
    assert "Russian" in t("prompt_language_directive")


def test_projects_strings_defined_in_all_languages() -> None:
    for lang in ("en", "ru"):
        assert "btn_projects" in STRINGS[lang]
        assert "btn_new_chat" in STRINGS[lang]
        assert "btn_back_to_projects" in STRINGS[lang]
        assert "projects_title" in STRINGS[lang]
        assert "project_chats_title" in STRINGS[lang]
        assert "project_chats_none" in STRINGS[lang]
        assert "toast_new_chat_started" in STRINGS[lang]



def test_ru_toast_mode_is_translated() -> None:
    assert STRINGS["ru"]["toast_mode"] == "Режим: {value}"
    set_language("ru")
    assert t("toast_mode", value="plan") == "Режим: plan"


def test_t_survives_malformed_format_string(monkeypatch) -> None:
    """A stray brace in a translation must not raise ValueError mid-turn."""
    monkeypatch.setitem(STRINGS["en"], "broken_fmt", "bad {!bad} and { here")
    assert t("broken_fmt", value="x") == "bad {!bad} and { here"


_ACTIVE_COMMANDS = (
    "/start", "/help", "/status", "/info", "/settings", "/model", "/effort", "/timeout",
    "/mode", "/reset", "/stop", "/queue", "/usage", "/compact", "/image", "/files", "/thinking",
    "/sessions",
)


@pytest.mark.parametrize("lang", SUPPORTED_LANGUAGES)
@pytest.mark.parametrize("key", ["help", "welcome"])
def test_help_and_welcome_list_every_active_command(lang: str, key: str) -> None:
    text = STRINGS[lang][key]
    missing = [c for c in _ACTIVE_COMMANDS if not re.search(re.escape(c) + r"(?![a-z])", text)]
    assert not missing, f"{lang}/{key} missing {missing}"


@pytest.mark.parametrize("lang", SUPPORTED_LANGUAGES)
def test_effort_texts_list_new_levels(lang: str) -> None:
    for key in ("help", "effort_usage"):
        assert "xhigh" in STRINGS[lang][key] and "max" in STRINGS[lang][key]


def test_help_commands_are_handled() -> None:
    """Every command advertised in /help must be handled by commands.py."""
    import inspect

    import src.core.commands

    source = inspect.getsource(src.core.commands.handle_text_command)
    for cmd in _ACTIVE_COMMANDS:
        assert f'"{cmd}"' in source, cmd


def test_no_catalogue_value_hardcodes_agy() -> None:
    for lang, cat in STRINGS.items():
        assert not [k for k, v in cat.items() if re.search(r"\bagy\b", v.replace("{agent}", ""))], lang


@pytest.mark.parametrize("lang", SUPPORTED_LANGUAGES)
def test_bot_commands_menu_covers_every_active_command(lang: str) -> None:
    from src.core.strings import bot_commands

    set_language(lang)
    menu = bot_commands()
    assert sorted("/" + c for c, _ in menu) == sorted(_ACTIVE_COMMANDS)
    for command, description in menu:
        # Telegram rejects the whole setMyCommands call if any entry breaks these limits.
        assert re.fullmatch(r"[a-z0-9_]{1,32}", command), command
        assert 1 <= len(description) <= 256, command
        assert not _PLACEHOLDER_RE.search(description), command
