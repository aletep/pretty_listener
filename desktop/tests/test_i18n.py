from __future__ import annotations

import unittest

from pretty_listener.i18n import (
    InterfaceTranslator,
    _ENGLISH_FRAGMENTS,
    _ENGLISH_TEXT,
    _FRAGMENT_CATALOGS,
    _TEXT_CATALOGS,
    resolve_interface_language,
)
from pretty_listener.settings import (
    LANGUAGE_ENGLISH,
    LANGUAGE_FRENCH,
    LANGUAGE_GERMAN,
    LANGUAGE_ITALIAN,
    LANGUAGE_PORTUGUESE,
    LANGUAGE_RUSSIAN,
    LANGUAGE_SPANISH,
    LANGUAGE_SYSTEM,
)


class InterfaceTranslationTest(unittest.TestCase):
    def test_system_language_uses_supported_locale_and_english_fallback(self) -> None:
        self.assertEqual(
            LANGUAGE_RUSSIAN,
            resolve_interface_language(LANGUAGE_SYSTEM, "ru_RU"),
        )
        self.assertEqual(
            LANGUAGE_ENGLISH,
            resolve_interface_language(LANGUAGE_SYSTEM, "en_US"),
        )
        self.assertEqual(
            LANGUAGE_GERMAN,
            resolve_interface_language(LANGUAGE_SYSTEM, "de_DE"),
        )
        self.assertEqual(
            LANGUAGE_FRENCH,
            resolve_interface_language(LANGUAGE_SYSTEM, "fr_FR.UTF-8"),
        )
        self.assertEqual(
            LANGUAGE_ITALIAN,
            resolve_interface_language(LANGUAGE_SYSTEM, "it-IT"),
        )
        self.assertEqual(
            LANGUAGE_SPANISH,
            resolve_interface_language(LANGUAGE_SYSTEM, "es_MX"),
        )
        self.assertEqual(
            LANGUAGE_PORTUGUESE,
            resolve_interface_language(LANGUAGE_SYSTEM, "pt_BR.UTF-8"),
        )
        self.assertEqual(
            LANGUAGE_ENGLISH,
            resolve_interface_language(LANGUAGE_SYSTEM, "nl_NL"),
        )
        self.assertEqual(
            LANGUAGE_RUSSIAN,
            resolve_interface_language(LANGUAGE_SYSTEM, "C"),
        )

    def test_explicit_language_overrides_system_locale(self) -> None:
        self.assertEqual(
            LANGUAGE_ENGLISH,
            resolve_interface_language(LANGUAGE_ENGLISH, "ru_RU"),
        )
        self.assertEqual(
            LANGUAGE_RUSSIAN,
            resolve_interface_language(LANGUAGE_RUSSIAN, "en_US"),
        )

    def test_english_translator_handles_static_and_dynamic_ui_text(self) -> None:
        translator = InterfaceTranslator(LANGUAGE_ENGLISH)

        self.assertEqual("Dialogs", translator.text("Диалоги"))
        self.assertEqual(
            "Dialog: Weekly call",
            translator.text("Диалог: Weekly call"),
        )

    def test_russian_translator_preserves_source_text(self) -> None:
        translator = InterfaceTranslator(LANGUAGE_RUSSIAN)

        self.assertEqual("Диалоги", translator.text("Диалоги"))

    def test_new_translators_handle_static_and_dynamic_ui_text(self) -> None:
        cases = (
            (LANGUAGE_GERMAN, "Dialoge", "Dialog: Weekly call", "Eingang: bereit"),
            (LANGUAGE_FRENCH, "Dialogues", "Dialogue : Weekly call", "Entrée : inactif"),
            (LANGUAGE_ITALIAN, "Dialoghi", "Dialogo: Weekly call", "Ingresso: inattivo"),
            (LANGUAGE_SPANISH, "Diálogos", "Diálogo: Weekly call", "Entrada: en espera"),
            (LANGUAGE_PORTUGUESE, "Diálogos", "Diálogo: Weekly call", "Entrada: aguardando"),
        )

        for language, expected_static, expected_dynamic, expected_meter in cases:
            with self.subTest(language=language):
                translator = InterfaceTranslator(language)
                self.assertEqual(expected_static, translator.text("Диалоги"))
                self.assertEqual(
                    expected_dynamic,
                    translator.text("Диалог: Weekly call"),
                )
                self.assertEqual(
                    expected_meter,
                    translator.text("Вход: ожидание"),
                )

    def test_all_translation_catalogs_cover_the_same_source_strings(self) -> None:
        exact_sources = set(_ENGLISH_TEXT)
        fragment_sources = {source for source, _ in _ENGLISH_FRAGMENTS}

        for language, catalog in _TEXT_CATALOGS.items():
            with self.subTest(language=language, catalog="exact"):
                self.assertEqual(exact_sources, set(catalog))
        for language, catalog in _FRAGMENT_CATALOGS.items():
            with self.subTest(language=language, catalog="fragments"):
                self.assertEqual(fragment_sources, {source for source, _ in catalog})


if __name__ == "__main__":
    unittest.main()
