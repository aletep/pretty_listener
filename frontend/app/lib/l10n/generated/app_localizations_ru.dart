// ignore: unused_import
import 'package:intl/intl.dart' as intl;
import 'app_localizations.dart';

// ignore_for_file: type=lint

/// The translations for Russian (`ru`).
class AppLocalizationsRu extends AppLocalizations {
  AppLocalizationsRu([String locale = 'ru']) : super(locale);

  @override
  String get appName => 'Pretty Listener';

  @override
  String get loginTitle => 'Разговоры, к которым легко вернуться';

  @override
  String get loginSubtitle =>
      'Записывайте или импортируйте аудио, а затем работайте с расшифровкой, спикерами и итогами на любом устройстве.';

  @override
  String get continueGoogle => 'Продолжить с Google';

  @override
  String get continueYandex => 'Продолжить с Яндексом';

  @override
  String get continuePrettyListener => 'Войти через Pretty Listener';

  @override
  String get freeForever => 'Бесплатно. Банковская карта не нужна.';

  @override
  String get privacy => 'Конфиденциальность';

  @override
  String get terms => 'Условия';

  @override
  String get demoNotice =>
      'В режиме предпросмотра используются примеры, а изменения хранятся на этом устройстве.';

  @override
  String get authUnavailable =>
      'Облачный вход не настроен для этого окружения.';

  @override
  String get tryDemo => 'Открыть предпросмотр';

  @override
  String get authProgress => 'Открываем безопасный вход…';

  @override
  String get navDialogs => 'Диалоги';

  @override
  String get navRecord => 'Запись';

  @override
  String get navImport => 'Импорт';

  @override
  String get navSpeakers => 'Спикеры';

  @override
  String get navSettings => 'Настройки';

  @override
  String get dialogsTitle => 'Диалоги';

  @override
  String get dialogsSubtitle =>
      'Найдите, продолжите или пересмотрите любой разговор.';

  @override
  String get newDialog => 'Новый диалог';

  @override
  String get emptyDialogs => 'Диалогов пока нет';

  @override
  String get emptyDialogsBody =>
      'Начните запись или импортируйте аудиофайл. Расшифровка появится здесь.';

  @override
  String get createFirst => 'Создать первый диалог';

  @override
  String get searchDialogs => 'Поиск диалогов';

  @override
  String get untitled => 'Диалог без названия';

  @override
  String get rename => 'Переименовать';

  @override
  String get delete => 'Удалить';

  @override
  String get cancel => 'Отмена';

  @override
  String get save => 'Сохранить';

  @override
  String get create => 'Создать';

  @override
  String get dialogTitle => 'Название диалога';

  @override
  String get transcript => 'Расшифровка';

  @override
  String get speakers => 'Спикеры';

  @override
  String get summary => 'Итоги';

  @override
  String get export => 'Экспорт';

  @override
  String get searchTranscript => 'Поиск по расшифровке';

  @override
  String get noTranscript => 'Расшифровки пока нет';

  @override
  String get noTranscriptBody =>
      'Запишите аудио в этом диалоге или дождитесь обработки импортированного файла.';

  @override
  String get startRecording => 'Начать запись';

  @override
  String get live => 'Эфир';

  @override
  String get processing => 'Обработка';

  @override
  String get synced => 'Синхронизировано';

  @override
  String get offline => 'Нет сети';

  @override
  String get recordTitle => 'Записать разговор';

  @override
  String get recordSubtitle =>
      'Устройство записывает звук, а backend Pretty Listener выполняет обработку.';

  @override
  String get start => 'Начать';

  @override
  String get stop => 'Остановить';

  @override
  String get pause => 'Пауза';

  @override
  String get resume => 'Продолжить';

  @override
  String get microphonePermission => 'Для записи нужен доступ к микрофону.';

  @override
  String get recording => 'Идёт запись';

  @override
  String get recordingReady => 'Готово к записи';

  @override
  String get uploading => 'Загружаем аудио…';

  @override
  String get recordingFinished =>
      'Запись сохранена. Обработка продолжается в диалоге.';

  @override
  String get importTitle => 'Импорт аудио';

  @override
  String get importSubtitle =>
      'Выберите существующую запись, и backend превратит её в диалог с поиском.';

  @override
  String get chooseFile => 'Выбрать аудиофайл';

  @override
  String get supportedFiles =>
      'WAV, FLAC, MP3, M4A или OGG. Максимальный размер зависит от настроек сервера.';

  @override
  String get importing => 'Загружаем и готовим расшифровку…';

  @override
  String get importComplete =>
      'Импорт принят. За обработкой можно следить в диалоге.';

  @override
  String get importFailed => 'Не удалось импортировать файл.';

  @override
  String get summaryTitle => 'Итоги разговора';

  @override
  String get summaryEmpty => 'Итогов пока нет';

  @override
  String get summaryEmptyBody =>
      'Получите краткое резюме, решения и следующие шаги из расшифровки.';

  @override
  String get generateSummary => 'Сформировать итоги';

  @override
  String get generating => 'Формируем…';

  @override
  String get newVersion => 'Новая версия';

  @override
  String get copied => 'Скопировано';

  @override
  String get exportTitle => 'Используйте разговор дальше';

  @override
  String get exportBody =>
      'Подготовьте аккуратную копию для заметок, письма или другого пространства.';

  @override
  String get plainText => 'Обычный текст';

  @override
  String get markdown => 'Markdown';

  @override
  String get copy => 'Копировать';

  @override
  String get share => 'Поделиться';

  @override
  String get download => 'Скачать';

  @override
  String get includeTimestamps => 'Добавить время';

  @override
  String get includeSpeakers => 'Добавить имена спикеров';

  @override
  String get exportPreview => 'Предпросмотр';

  @override
  String get speakersTitle => 'Спикеры';

  @override
  String get speakersSubtitle =>
      'Дайте знакомым голосам понятные имена, чтобы расшифровку было проще читать.';

  @override
  String get newSpeaker => 'Новый спикер';

  @override
  String get merge => 'Объединить';

  @override
  String get renameSpeaker => 'Переименовать спикера';

  @override
  String get noSpeakers => 'Спикеры появятся после расшифровки.';

  @override
  String get speakerName => 'Имя спикера';

  @override
  String get settingsTitle => 'Настройки';

  @override
  String get appearance => 'Оформление';

  @override
  String get theme => 'Тема';

  @override
  String get themeSystem => 'Системная';

  @override
  String get themeLight => 'Светлая';

  @override
  String get themeDark => 'Тёмная';

  @override
  String get language => 'Язык';

  @override
  String get account => 'Учётная запись';

  @override
  String get signedInAs => 'Выполнен вход';

  @override
  String get logOut => 'Выйти';

  @override
  String get backendStatus => 'Подключение';

  @override
  String get demoMode => 'Данные предпросмотра на этом устройстве';

  @override
  String get cloudConnected => 'Подключено к Pretty Listener Cloud';

  @override
  String get privacyTitle => 'Данные и конфиденциальность';

  @override
  String get voiceprints => 'Распознавание голосов';

  @override
  String get voiceprintsBody =>
      'Голосовые отпечатки создаются только после явного согласия, которое можно отозвать в настройках аккаунта.';

  @override
  String get deviceStorage =>
      'Недавние диалоги кэшируются для надёжного доступа. Токены входа хранятся в защищённом хранилище.';

  @override
  String get about => 'О приложении';

  @override
  String get version => 'Версия';

  @override
  String get deleteDialogTitle => 'Удалить диалог?';

  @override
  String get deleteDialogBody =>
      'Диалог и его расшифровка будут удалены из аккаунта. Это действие нельзя отменить.';

  @override
  String get errorTitle => 'Что-то пошло не так';

  @override
  String get retry => 'Повторить';

  @override
  String get featureUnavailable =>
      'Эта возможность пока не поддерживается backend.';

  @override
  String get saved => 'Сохранено';

  @override
  String get menu => 'Меню';

  @override
  String get back => 'Назад';

  @override
  String get close => 'Закрыть';

  @override
  String get selectLanguage => 'Выбрать язык';

  @override
  String get recordingPrivacy =>
      'Убедитесь, что все участники знают о записи разговора.';

  @override
  String get sampleMeeting => 'Синхронизация по продукту';

  @override
  String get sampleInterview => 'Исследовательское интервью';

  @override
  String get sampleNotes => 'Голосовые заметки';

  @override
  String get cloudSupportedFiles => 'WAV или FLAC, до 25 МиБ на файл.';

  @override
  String get importTooLarge =>
      'Файл превышает лимит импорта 25 МиБ. Разделите или сожмите аудио перед импортом.';
}
