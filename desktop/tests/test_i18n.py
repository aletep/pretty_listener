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

    def test_memory_hard_block_messages_are_fully_localized(self) -> None:
        source = (
            "Локальную AI-модель нельзя безопасно запустить.\n\n"
            "Недостаточно свободной RAM/VRAM.\n\n"
            "Уменьшите контекст, выберите меньшую модель или освободите память."
        )
        expected = {
            LANGUAGE_ENGLISH: (
                "The local AI model cannot be started safely.\n\n"
                "Not enough free RAM/VRAM.\n\n"
                "Reduce the context, choose a smaller model, or free up memory."
            ),
            LANGUAGE_GERMAN: (
                "Das lokale KI-Modell kann nicht sicher gestartet werden.\n\n"
                "Nicht genügend freier RAM/VRAM.\n\n"
                "Verringern Sie den Kontext, wählen Sie ein kleineres Modell oder geben Sie Speicher frei."
            ),
            LANGUAGE_FRENCH: (
                "Le modèle IA local ne peut pas être lancé en toute sécurité.\n\n"
                "Pas assez de RAM/VRAM disponible.\n\n"
                "Réduisez le contexte, choisissez un modèle plus petit ou libérez de la mémoire."
            ),
            LANGUAGE_ITALIAN: (
                "Non è possibile avviare in sicurezza il modello IA locale.\n\n"
                "RAM/VRAM libera insufficiente.\n\n"
                "Riduci il contesto, scegli un modello più piccolo o libera memoria."
            ),
            LANGUAGE_SPANISH: (
                "El modelo de IA local no se puede iniciar de forma segura.\n\n"
                "No hay suficiente RAM/VRAM libre.\n\n"
                "Reduzca el contexto, elija un modelo más pequeño o libere memoria."
            ),
            LANGUAGE_PORTUGUESE: (
                "Não é possível iniciar o modelo de IA local com segurança.\n\n"
                "RAM/VRAM livre insuficiente.\n\n"
                "Reduza o contexto, escolha um modelo menor ou libere memória."
            ),
        }
        expected_loading = {
            LANGUAGE_ENGLISH: "The local AI model cannot be loaded safely.",
            LANGUAGE_GERMAN: "Das lokale KI-Modell kann nicht sicher geladen werden.",
            LANGUAGE_FRENCH: (
                "Le modèle IA local ne peut pas être chargé en toute sécurité."
            ),
            LANGUAGE_ITALIAN: (
                "Non è possibile caricare in sicurezza il modello IA locale."
            ),
            LANGUAGE_SPANISH: (
                "El modelo de IA local no se puede cargar de forma segura."
            ),
            LANGUAGE_PORTUGUESE: (
                "Não é possível carregar o modelo de IA local com segurança."
            ),
        }

        for language, translated in expected.items():
            with self.subTest(language=language):
                translator = InterfaceTranslator(language)
                self.assertEqual(translated, translator.text(source))
                self.assertEqual(
                    expected_loading[language],
                    translator.text(
                        "Локальную AI-модель нельзя безопасно загрузить."
                    ),
                )

    def test_summary_export_and_editing_messages_are_fully_localized(self) -> None:
        static_sources = {
            "Скачивание саммери",
            "Выберите сохранённую версию саммери",
            "Форматы саммери",
            "Скачать саммери",
            "Сохранить выбранную версию саммери",
            "Редактировать саммери",
            "Сохранить · Ctrl+S",
            "Сохранить саммери",
            "Выйти из редактирования",
            "Редактировать реплику",
            "Сохранить реплику",
            "Выберите сохранённую версию саммери.",
            "Эта версия саммери уже была изменена. Скопируйте свои правки, выйдите из редактора и откройте версию заново.",
            "Не удалось сохранить саммери:\n",
            "Саммери сохранено",
            "Эта реплика уже была изменена. Скопируйте свои правки и откройте диалог заново.",
            "Не удалось сохранить реплику:\n",
            "Реплика сохранена",
            "Есть несохранённые изменения. При переходе они будут потеряны.\n\nСохраните их кнопкой с дискетой или сочетанием Ctrl+S.",
            "Сохранить",
            "Не сохранять",
            "Остановите текущую операцию перед экспортом саммери.",
            "Выберите хотя бы один формат для экспорта саммери.",
            "Куда сохранить саммери",
            "Не удалось экспортировать саммери:\n",
        }
        languages = (
            LANGUAGE_ENGLISH,
            LANGUAGE_GERMAN,
            LANGUAGE_FRENCH,
            LANGUAGE_ITALIAN,
            LANGUAGE_SPANISH,
            LANGUAGE_PORTUGUESE,
        )

        self.assertLessEqual(static_sources, set(_ENGLISH_TEXT))
        for language in languages:
            with self.subTest(language=language, kind="static"):
                catalog = _TEXT_CATALOGS[language]
                self.assertLessEqual(static_sources, set(catalog))
                translator = InterfaceTranslator(language)
                for source in static_sources:
                    self.assertNotEqual(source, translator.text(source))

        expected_dynamic = {
            LANGUAGE_ENGLISH: (
                "Summary: Weekly call · version #7",
                "Could not save summary:\nDB error",
                "Could not save utterance:\nDB error",
                "Could not export summary:\nDB error",
                "Summary exported.\nFiles:\ncall.md",
            ),
            LANGUAGE_GERMAN: (
                "Zusammenfassung: Weekly call · Version #7",
                "Zusammenfassung konnte nicht gespeichert werden:\nDB error",
                "Äußerung konnte nicht gespeichert werden:\nDB error",
                "Zusammenfassung konnte nicht exportiert werden:\nDB error",
                "Zusammenfassung exportiert.\nDateien:\ncall.md",
            ),
            LANGUAGE_FRENCH: (
                "Résumé : Weekly call · version n°7",
                "Impossible d’enregistrer le résumé :\nDB error",
                "Impossible d’enregistrer la réplique :\nDB error",
                "Impossible d’exporter le résumé :\nDB error",
                "Résumé exporté.\nFichiers :\ncall.md",
            ),
            LANGUAGE_ITALIAN: (
                "Riepilogo: Weekly call · versione n. 7",
                "Impossibile salvare il riepilogo:\nDB error",
                "Impossibile salvare la frase:\nDB error",
                "Impossibile esportare il riepilogo:\nDB error",
                "Riepilogo esportato.\nFile:\ncall.md",
            ),
            LANGUAGE_SPANISH: (
                "Resumen: Weekly call · versión n.º 7",
                "No se pudo guardar el resumen:\nDB error",
                "No se pudo guardar la intervención:\nDB error",
                "No se pudo exportar el resumen:\nDB error",
                "Resumen exportado.\nArchivos:\ncall.md",
            ),
            LANGUAGE_PORTUGUESE: (
                "Resumo: Weekly call · versão n.º 7",
                "Não foi possível salvar o resumo:\nDB error",
                "Não foi possível salvar a fala:\nDB error",
                "Não foi possível exportar o resumo:\nDB error",
                "Resumo exportado.\nArquivos:\ncall.md",
            ),
        }
        dynamic_sources = (
            "Саммери: Weekly call · версия #7",
            "Не удалось сохранить саммери:\nDB error",
            "Не удалось сохранить реплику:\nDB error",
            "Не удалось экспортировать саммери:\nDB error",
            "Саммери сохранено.\nФайлы:\ncall.md",
        )
        for language, expected in expected_dynamic.items():
            with self.subTest(language=language, kind="dynamic"):
                translator = InterfaceTranslator(language)
                self.assertEqual(
                    expected,
                    tuple(translator.text(source) for source in dynamic_sources),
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
