from __future__ import annotations

from dataclasses import dataclass

from .i18n_catalogs import (
    FRENCH_FRAGMENTS,
    FRENCH_TEXT,
    GERMAN_FRAGMENTS,
    GERMAN_TEXT,
    ITALIAN_FRAGMENTS,
    ITALIAN_TEXT,
)
from .i18n_catalogs_es_pt import (
    PORTUGUESE_FRAGMENTS,
    PORTUGUESE_TEXT,
    SPANISH_FRAGMENTS,
    SPANISH_TEXT,
)
from .settings import (
    LANGUAGE_ENGLISH,
    LANGUAGE_FRENCH,
    LANGUAGE_GERMAN,
    LANGUAGE_ITALIAN,
    LANGUAGE_PORTUGUESE,
    LANGUAGE_RUSSIAN,
    LANGUAGE_SPANISH,
)


def resolve_interface_language(language_mode: str, system_locale: str | None) -> str:
    supported_languages = {
        LANGUAGE_RUSSIAN,
        LANGUAGE_ENGLISH,
        LANGUAGE_GERMAN,
        LANGUAGE_FRENCH,
        LANGUAGE_ITALIAN,
        LANGUAGE_SPANISH,
        LANGUAGE_PORTUGUESE,
    }
    if language_mode in supported_languages:
        return language_mode
    locale_name = (system_locale or "").strip().lower().replace("-", "_")
    if locale_name.startswith("ru") or locale_name in {"", "c", "posix"}:
        return LANGUAGE_RUSSIAN
    for language in (
        LANGUAGE_ENGLISH,
        LANGUAGE_GERMAN,
        LANGUAGE_FRENCH,
        LANGUAGE_ITALIAN,
        LANGUAGE_SPANISH,
        LANGUAGE_PORTUGUESE,
    ):
        if locale_name.startswith(language):
            return language
    return LANGUAGE_ENGLISH


@dataclass(frozen=True)
class InterfaceTranslator:
    language: str

    def text(self, value: str) -> str:
        if self.language == LANGUAGE_RUSSIAN or not value:
            return value
        catalog = _TEXT_CATALOGS.get(self.language)
        fragments = _FRAGMENT_CATALOGS.get(self.language)
        if catalog is None or fragments is None:
            return value
        exact = catalog.get(value)
        if exact is None and self.language != LANGUAGE_ENGLISH:
            exact = _ENGLISH_TEXT.get(value)
        if exact is not None:
            return exact
        translated = value
        for source, target in fragments:
            translated = translated.replace(source, target)
        if translated == value and self.language != LANGUAGE_ENGLISH:
            for source, target in _ENGLISH_FRAGMENTS:
                translated = translated.replace(source, target)
        return translated


_ENGLISH_TEXT = {
    "Я": "Me",
    "Да": "Yes",
    "Нет": "No",
    "Авто": "Auto",
    "Белый": "White",
    "Синий": "Blue",
    "Чёрный": "Black",
    "Системный": "System",
    "Русский": "Russian",
    "Английский": "English",
    "Ожидание": "Idle",
    "Прослушивание": "Listening",
    "Интерфейс": "Interface",
    "Цвет интерфейса": "Interface color",
    "Язык интерфейса": "Interface language",
    "Диаризация файлов": "File diarization",
    "Community-1 (рекомендуется)": "Community-1 (recommended)",
    "ONNX алгоритм": "ONNX algorithm",
    "Community-1 установлен": "Community-1 is installed",
    "Community-1 не установлен: используйте команду установки": (
        "Community-1 is not installed: use the install command"
    ),
    "Язык интерфейса изменится после перезапуска Pretty Listener.": (
        "The interface language will change after Pretty Listener is restarted."
    ),
    "Диалоги": "Dialogs",
    "Новый": "New",
    "Распознать": "Transcribe",
    "Переименовать": "Rename",
    "Удалить": "Delete",
    "Чат": "Chat",
    "Собеседники": "Speakers",
    "Скачивание": "Export",
    "Саммери": "Summary",
    "● Старт": "● Start",
    "Ⅱ Пауза": "Ⅱ Pause",
    "■ Стоп": "■ Stop",
    "Start / продолжить": "Start / resume",
    "Пауза импорта": "Pause import",
    "Настройки": "Settings",
    "Поиск в чате": "Search chat",
    "Предыдущее совпадение": "Previous match",
    "Следующее совпадение": "Next match",
    "Обновить": "Refresh",
    "Объединить": "Merge",
    "Удалить метки": "Remove labels",
    "Имя": "Name",
    "Основной": "Canonical",
    "Фразы": "Utterances",
    "Скачивание чата": "Chat export",
    "Форматы": "Formats",
    "Время": "Time",
    "Собеседник": "Speaker",
    "Источник": "Source",
    "Имя + источник": "Name + source",
    "Не добавлять": "Omit",
    "Скачать": "Export",
    "Сохранить выбранный диалог": "Export the selected dialog",
    "Выберите диалог для экспорта": "Select a dialog to export",
    "Строка экспорта: дата время / собеседник / текст": (
        "Export line: date and time / speaker / text"
    ),
    "Скачивание саммери": "Summary export",
    "Выберите сохранённую версию саммери": (
        "Select a saved summary version"
    ),
    "Форматы саммери": "Summary formats",
    "Скачать саммери": "Export summary",
    "Сохранить выбранную версию саммери": (
        "Export the selected summary version"
    ),
    "Подготовить саммери": "Prepare summary",
    "Собрать структурное саммери текущего диалога": (
        "Create a structured summary of the current dialog"
    ),
    "Саммери: idle": "Summary: idle",
    "Саммери: подготовка": "Summary: preparing",
    "Саммери: готово": "Summary: done",
    "Здесь появится саммери выбранного диалога": (
        "The selected dialog summary will appear here"
    ),
    "Редактировать саммери": "Edit summary",
    "Сохранить · Ctrl+S": "Save · Ctrl+S",
    "Сохранить саммери": "Save summary",
    "Выйти из редактирования": "Exit edit mode",
    "Редактировать реплику": "Edit utterance",
    "Сохранить реплику": "Save utterance",
    "Саммери ещё не подготовлено": "No summary has been prepared yet",
    "Выберите диалог для саммери.": "Select a dialog to summarize.",
    "В выбранном диалоге пока нет фраз.": "The selected dialog has no utterances yet.",
    "Распознавание: idle": "Transcription: idle",
    "Обработка: idle": "Processing: idle",
    "Распознавание речи": "Speech recognition",
    "Модель STT": "STT model",
    "Железо STT": "STT device",
    "Процессы STT": "STT processes",
    "Backend STT": "STT backend",
    "Расчёт STT": "STT estimate",
    "Память STT": "STT memory",
    "Загрузка моделей": "Model downloads",
    "Маршрут Hugging Face": "Hugging Face route",
    "Профиль": "Profile",
    "Авто: проверить proxy и direct": "Auto: compare proxy and direct",
    "Системный proxy": "System proxy",
    "Прямое подключение": "Direct connection",
    "Максимум скорости": "Maximum speed",
    "Баланс": "Balanced",
    "Стабильный": "Stable",
    "AI / Саммери": "AI / Summary",
    "Модели": "Models",
    "Модель AI": "AI model",
    "Контекст модели": "Model context",
    "Контекст": "Context",
    " токенов": " tokens",
    "Железо AI": "AI device",
    "Оценка": "Estimate",
    "Память": "Memory",
    "Распределение": "Allocation",
    "Больший контекст вмещает больше текста, но увеличивает расход RAM/VRAM на KV-кэш и может замедлить генерацию.": (
        "A larger context fits more text, but increases RAM/VRAM use for the "
        "KV cache and may slow generation."
    ),
    "Локальный GGUF": "Local GGUF",
    "Не выбран": "Not selected",
    "Выбрать...": "Browse...",
    "Выбрать GGUF-модель": "Select a GGUF model",
    "Сбросить": "Clear",
    "Выбрать скачанный вручную GGUF-файл": "Select a manually downloaded GGUF file",
    "Не использовать внешний GGUF-файл": "Do not use an external GGUF file",
    "Скачать через Ollama": "Download with Ollama",
    "Открыть GGUF": "Open GGUF",
    "Копировать URL": "Copy URL",
    "Проверить API": "Test API",
    "Применить": "Apply",
    "Отмена": "Cancel",
    "Укажите API key.": "Enter an API key.",
    "Для API-саммери нужен API key.": "An API key is required for API summaries.",
    "API backend отправляет текст выбранного диалога внешнему провайдеру. Ключ хранится локально в settings.json.": (
        "The API backend sends the selected dialog text to an external provider. "
        "The key is stored locally in settings.json."
    ),
    "Авто выбирает самый мощный доступный CUDA GPU, иначе CPU. AMD/Intel GPU показаны только диагностически и пока не используются.": (
        "Auto selects the most powerful available CUDA GPU, otherwise CPU. "
        "AMD/Intel GPUs are currently shown for diagnostics only."
    ),
    "Авто сравнивает proxy и прямое подключение на коротком диапазоне. Загрузка идёт через Xet; при зависании приложение продолжает через параллельный HTTP Range и сохраняет partial между запусками.": (
        "Auto compares proxy and direct connections using a short range request. "
        "Downloads use Xet and fall back to parallel HTTP Range while preserving "
        "partial data between launches."
    ),
    "Основной путь: встроенный GGUF или скачанный вручную `.gguf` в поле `Локальный GGUF`. Встроенная загрузка использует Xet и автоматически переходит на возобновляемый HTTP Range при сетевых проблемах.": (
        "Primary path: built-in GGUF or a manually downloaded `.gguf` selected in "
        "the `Local GGUF` field. Built-in downloads use Xet and automatically fall "
        "back to resumable HTTP Range on network errors."
    ),
    "Путь к внешнему .gguf. Файл не копируется в каталог приложения.": (
        "Path to an external .gguf file. The file is not copied into the app directory."
    ),
    "Авто (встроенный GGUF)": "Auto (built-in GGUF)",
    "Встроенный GGUF / внешний файл": "Built-in GGUF / external file",
    "Авто (подобрать при подготовке)    —": "Auto (select when preparing)    —",
    "Открыть прямую ссылку GGUF, если она известна; иначе страницу модели": (
        "Open a direct GGUF link when available, otherwise the model page"
    ),
    "Скопировать прямую ссылку GGUF, если она известна; иначе страницу модели": (
        "Copy a direct GGUF link when available, otherwise the model page"
    ),
    "Закрыть настройки и выполнить `ollama pull` для выбранной модели": (
        "Close settings and run `ollama pull` for the selected model"
    ),
    "Настройки можно менять только когда запись и импорт остановлены.": (
        "Settings can only be changed while recording and import are stopped."
    ),
    "Настройки можно применять только когда приложение idle.": (
        "Settings can only be applied while the application is idle."
    ),
    "Остановите текущую операцию перед применением настроек.": (
        "Stop the current operation before applying settings."
    ),
    "Выбранное устройство не поддерживается.": "The selected device is not supported.",
    "Выбранное AI-устройство не поддерживается.": (
        "The selected AI device is not supported."
    ),
    "Выбранная AI-модель может быть тяжёлой для текущего железа.": (
        "The selected AI model may be too demanding for this hardware."
    ),
    "Выбранное количество процессов выше безопасной рекомендации.\nЭто может привести к нехватке памяти при тяжёлых моделях.\nПрименить настройки?": (
        "The selected process count is above the safe recommendation.\n"
        "Heavy models may run out of memory.\nApply settings?"
    ),
    "Вы выбрали больше процессов, чем рекомендует RAM guard. Импорт начнёт с 1 worker и будет повышать лимит постепенно. При OOM приложение откатится к последнему стабильному лимиту.": (
        "You selected more processes than recommended by the RAM guard. Import "
        "will start with one worker and ramp up gradually. After an OOM it will "
        "fall back to the last stable limit."
    ),
    "Начать live-запись": "Start live recording",
    "Продолжить распознавание файла": "Resume file transcription",
    "Модель загружается": "The model is loading",
    "AI / Саммери выполняется": "AI / Summary is running",
    "Остановить подготовку саммери": "Stop summary generation",
    "Start недоступен во время текущей операции": (
        "Start is unavailable during the current operation"
    ),
    "Нет выбранного диалога": "No dialog selected",
    "Создайте или выберите диалог.": "Create or select a dialog.",
    "Выберите диалог.": "Select a dialog.",
    "Название диалога:": "Dialog name:",
    "Что распознать:": "What do you want to transcribe?",
    "Файл": "File",
    "Папка": "Folder",
    "Как импортировать папку:": "How should the folder be imported?",
    "Каждый файл = отдельный диалог": "Each file = a separate dialog",
    "Вся папка = один диалог": "Entire folder = one dialog",
    "Как импортировать аудио из контейнера:": (
        "How should audio be imported from this container?"
    ),
    "Авто: основная аудиодорожка · mono mix": (
        "Auto: default audio stream · mono mix"
    ),
    "Все аудиодорожки · отдельные диалоги": (
        "All audio streams · separate dialogs"
    ),
    "Выбранный файл не похож на поддерживаемое медиа.": (
        "The selected file is not a supported media file."
    ),
    "В выбранной папке не найдено поддерживаемых медиафайлов.": (
        "No supported media files were found in the selected folder."
    ),
    "Для распознавания файлов нужны ffmpeg и ffprobe.\nУстановите их командой: sudo apt install ffmpeg\nСейчас не найдено: ": (
        "ffmpeg and ffprobe are required for file transcription.\n"
        "Install them with: sudo apt install ffmpeg\nMissing: "
    ),
    "Имя собеседника:": "Speaker name:",
    "Объединить в:": "Merge into:",
    "Выберите ровно одного собеседника.": "Select exactly one speaker.",
    "Выберите хотя бы одного собеседника.": "Select at least one speaker.",
    "Выберите хотя бы двух собеседников.": "Select at least two speakers.",
    "Выберите хотя бы один формат для экспорта.": (
        "Select at least one export format."
    ),
    "Куда сохранить чат": "Choose export folder",
    "Выберите сохранённую версию саммери.": (
        "Select a saved summary version."
    ),
    "Эта версия саммери уже была изменена. Скопируйте свои правки, выйдите из редактора и откройте версию заново.": (
        "This summary version has already been modified. Copy your changes, "
        "exit the editor, and reopen the version."
    ),
    "Саммери сохранено": "Summary saved",
    "Эта реплика уже была изменена. Скопируйте свои правки и откройте диалог заново.": (
        "This utterance has already been modified. Copy your changes and "
        "reopen the dialog."
    ),
    "Не удалось сохранить реплику:\n": "Could not save utterance:\n",
    "Реплика сохранена": "Utterance saved",
    "Есть несохранённые изменения. При переходе они будут потеряны.\n\nСохраните их кнопкой с дискетой или сочетанием Ctrl+S.": (
        "There are unsaved changes. They will be lost if you continue.\n\n"
        "Save them with the disk button or Ctrl+S."
    ),
    "Сохранить": "Save",
    "Не сохранять": "Don't save",
    "Остановите текущую операцию перед экспортом саммери.": (
        "Stop the current operation before exporting a summary."
    ),
    "Выберите хотя бы один формат для экспорта саммери.": (
        "Select at least one format for summary export."
    ),
    "Куда сохранить саммери": "Choose summary export folder",
    "Готовлю саммери...": "Preparing summary...",
    "Саммери готово": "Summary ready",
    "Саммери остановлено": "Summary stopped",
    "Саммери остановлено.": "Summary stopped.",
    "Останавливаю саммери...": "Stopping summary...",
    "Ошибка саммери": "Summary error",
    "Не удалось подготовить саммери:\n": "Could not prepare summary:\n",
    "Не удалось сохранить саммери:\n": "Could not save summary:\n",
    "Не удалось экспортировать саммери:\n": "Could not export summary:\n",
    "Не удалось экспортировать диалог:\n": "Could not export dialog:\n",
    "Не удалось загрузить модель:\n": "Could not load model:\n",
    "Не удалось загрузить AI-модель:\n": "Could not load AI model:\n",
    "Ошибка загрузки модели": "Model loading error",
    "Ошибка загрузки AI-модели": "AI model loading error",
    "Загрузка AI": "AI model loading",
    "Загрузка модели остановлена; прогресс сохранён": (
        "Model download stopped; progress was preserved"
    ),
    "Загрузка AI-модели остановлена; прогресс сохранён": (
        "AI model download stopped; progress was preserved"
    ),
    "Модель найдена в локальном кэше": "Model found in the local cache",
    "Модель уже есть в локальном кэше.": "The model is already in the local cache.",
    "Модель скачана, выбранный STT backend загружает её в память.": (
        "Model downloaded; the selected STT backend is loading it into memory."
    ),
    "Parakeet TDT v3 Q8 работает через CPU backend NeMo-Speech.": (
        "Parakeet TDT v3 Q8 uses the NeMo-Speech CPU backend."
    ),
    "Parakeet использует один CPU-процесс: один запуск NeMo-Speech загружает модель один раз на задание распознавания.": (
        "Parakeet uses one CPU process: each NeMo-Speech run loads the model once per recognition job."
    ),
    "Проверяю целостность NeMo-Speech и Parakeet. Модель будет загружаться один раз на задание распознавания.": (
        "Verifying NeMo-Speech and Parakeet integrity. The model will be loaded once per recognition job."
    ),
    "Проверяю установку NeMo-Speech и Parakeet. После проверки модель будет загружаться один раз на задание распознавания.": (
        "Checking the NeMo-Speech and Parakeet installation. After verification, the model will be loaded once per recognition job."
    ),
    "Проверка кэша": "Checking cache",
    "Переход на HTTP": "Switching to HTTP",
    "Загрузка в память": "Loading into memory",
    "Готово": "Done",
    "Ошибка": "Error",
}


_ENGLISH_FRAGMENTS = tuple(
    sorted(
        {
            "Настройки применены": "Settings applied",
            "Диалог сохранён": "Dialog exported",
            "Диалог: ": "Dialog: ",
            "Созвон ": "Call ",
            "Саммери сохранено.\nФайлы:\n": "Summary exported.\nFiles:\n",
            "Не удалось сохранить саммери:\n": "Could not save summary:\n",
            "Не удалось сохранить реплику:\n": "Could not save utterance:\n",
            "Не удалось экспортировать саммери:\n": "Could not export summary:\n",
            "Саммери сохранено": "Summary saved",
            "Саммери: ": "Summary: ",
            " · версия #": " · version #",
            "Обработка: ": "Processing: ",
            "Распознавание: ": "Transcription: ",
            "Скачивание/загрузка модели: ": "Downloading/loading model: ",
            "Скачивание/загрузка": "Downloading/loading",
            "Скачивание AI-модели ": "Downloading AI model ",
            "Скачивание ": "Downloading ",
            "Загрузка в память: ": "Loading into memory: ",
            "Загрузка в память": "Loading into memory",
            "Вход: ": "Input: ",
            "Выход: ": "Output: ",
            "ожидание": "idle",
            "голос": "voice",
            "уровень": "level",
            "речь": "speech",
            "тишина": "silence",
            "Анализ голосов": "Voice analysis",
            "анализ голосов": "voice analysis",
            "поиск речи": "speech scan",
            "транскрибация": "transcription",
            "сохранение": "saving",
            "нарезка": "turn cutting",
            "извлечение": "extraction",
            "извлечение фактов": "fact extraction",
            "объединение": "merging",
            "оформление": "formatting",
            "проверка качества": "quality check",
            "сжатие": "compression",
            "повторная генерация": "retry generation",
            "скачивание модели": "model download",
            "модель готова": "model ready",
            "генерация": "generation",
            "подготовка": "preparing",
            "Импорт завершен с предупреждениями:\n": "Import completed with warnings:\n",
            "Импорт завершен": "Import completed",
            "Импорт остановлен": "Import stopped",
            "Импорт на паузе": "Import paused",
            "Импорт продолжается": "Import resumed",
            "Останавливаю импорт": "Stopping import",
            "Импорт идет": "Import is running",
            "Импорт ": "Import ",
            "Нет файлов для импорта.": "No files to import.",
            "Только ": "Only ",
            "L/R в отдельные диалоги": "L/R in separate dialogs",
            "Вы хотите удалить ": "Do you want to remove ",
            " собеседников, вы уверены?": " speakers, are you sure?",
            "Удалить диалог «": "Delete dialog “",
            "» навсегда?\nТекст, timestamps и voiceprints этого диалога будут удалены.": (
                "” permanently?\nIts text, timestamps, and voiceprints will be deleted."
            ),
            "Остановите запись перед сменой диалога.": (
                "Stop recording before switching dialogs."
            ),
            "Остановите текущую операцию перед ": "Stop the current operation before ",
            "Остановите запись или импорт перед ": "Stop recording or import before ",
            "Выбрана модель ": "Selected model ",
            ": ещё не загружалась": ": not loaded yet",
            "AI-модель: ": "AI model: ",
            "AI-модель готова: ": "AI model ready: ",
            "Локальную AI-модель нельзя безопасно запустить.": (
                "The local AI model cannot be started safely."
            ),
            "Локальную AI-модель нельзя безопасно загрузить.": (
                "The local AI model cannot be loaded safely."
            ),
            "Недостаточно свободной RAM/VRAM.": "Not enough free RAM/VRAM.",
            "Уменьшите контекст, выберите меньшую модель или освободите память.": (
                "Reduce the context, choose a smaller model, or free up memory."
            ),
            "Будет загружена AI-модель «": "The AI model “",
            " требует примерно ": " requires approximately ",
            " модель «": " model “",
            "примерно ": "approximately ",
            " примерно ": " approximately ",
            " RAM при ": " RAM with ",
            "рекомендуется ": "recommended ",
            " · целевой максимум ": " · target maximum ",
            " · очередь: ": " · queue: ",
            " · готово ": " · completed ",
            " готово": " done",
            " готова": " ready",
            "повторы: ": "retries: ",
            "осталось ~": "remaining ~",
            " символов": " characters",
            " процессах": " processes",
            " файл(ов)": " file(s)",
            " фраз": " utterances",
            " из ": " of ",
            "\n...и ещё ": "\n...and ",
            "\n...и еще ": "\n...and ",
            "Ссылка скопирована:\n": "Link copied:\n",
            "API ошибка: ": "API error: ",
            "API отвечает: ": "API responded: ",
            "Авто-подбор: ": "Auto selection: ",
            "Авто → ": "Auto → ",
            " · будет выбрана ": " · will select ",
            " · внешний GGUF": " · external GGUF",
            "Собеседники пересобраны": "Speakers rebuilt",
            "Недостаточно памяти, импорт остановлен": (
                "Not enough memory; import was stopped"
            ),
            "RAM предел найден: workers ": "RAM limit found: workers ",
            ", продолжаю безопасно": ", continuing safely",
            ": RAM предел, повторю безопаснее": ": RAM limit; retrying safely",
        }.items(),
        key=lambda item: len(item[0]),
        reverse=True,
    )
)


_TEXT_CATALOGS = {
    LANGUAGE_ENGLISH: _ENGLISH_TEXT,
    LANGUAGE_GERMAN: GERMAN_TEXT,
    LANGUAGE_FRENCH: FRENCH_TEXT,
    LANGUAGE_ITALIAN: ITALIAN_TEXT,
    LANGUAGE_SPANISH: SPANISH_TEXT,
    LANGUAGE_PORTUGUESE: PORTUGUESE_TEXT,
}

_FRAGMENT_CATALOGS = {
    LANGUAGE_ENGLISH: _ENGLISH_FRAGMENTS,
    LANGUAGE_GERMAN: GERMAN_FRAGMENTS,
    LANGUAGE_FRENCH: FRENCH_FRAGMENTS,
    LANGUAGE_ITALIAN: ITALIAN_FRAGMENTS,
    LANGUAGE_SPANISH: SPANISH_FRAGMENTS,
    LANGUAGE_PORTUGUESE: PORTUGUESE_FRAGMENTS,
}
