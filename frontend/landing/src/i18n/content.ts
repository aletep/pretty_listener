export const locales = ['en', 'ru', 'de', 'fr', 'it', 'es', 'pt'] as const;

export type Locale = (typeof locales)[number];

export const localeNames: Record<Locale, string> = {
  en: 'English',
  ru: 'Русский',
  de: 'Deutsch',
  fr: 'Français',
  it: 'Italiano',
  es: 'Español',
  pt: 'Português',
};

type Item = { title: string; text: string };
type FaqItem = { question: string; answer: string };

export type LandingCopy = {
  meta: { title: string; description: string };
  nav: { product: string; workflow: string; privacy: string; faq: string; signIn: string };
  hero: {
    heading: string;
    value: string;
    body: string;
    primary: string;
    secondary: string;
    reassurance: string;
  };
  outcomes: Item[];
  workflow: { kicker: string; title: string; lead: string; steps: Item[] };
  proof: {
    kicker: string;
    title: string;
    lead: string;
    dialog: string;
    recording: string;
    search: string;
    match: string;
    self: string;
    remote: string;
    selfText: string;
    remoteText: string;
    summaryTitle: string;
    summaryText: string;
  };
  benefits: { kicker: string; title: string; items: Item[] };
  useCases: { title: string; items: Item[] };
  platforms: { kicker: string; title: string; text: string; labels: string[] };
  privacy: { kicker: string; title: string; text: string; items: Item[]; link: string };
  free: { kicker: string; title: string; text: string; note: string };
  faq: { kicker: string; title: string; items: FaqItem[] };
  final: { title: string; text: string; primary: string };
  footer: { tagline: string; product: string; legal: string; terms: string; voiceprints: string };
  controls: { theme: string; language: string; menu: string };
};

export const content: Record<Locale, LandingCopy> = {
  en: {
    meta: {
      title: 'Meeting transcription and audio to text — Pretty Listener',
      description:
        'Transcribe meetings and audio to searchable text, identify speakers, create summaries, and work in the web, Android, or Linux app.',
    },
    nav: { product: 'Product', workflow: 'How it works', privacy: 'Privacy', faq: 'FAQ', signIn: 'Sign in' },
    hero: {
      heading: 'Meeting transcription and audio to text',
      value: 'Turn conversations into clear transcripts and useful summaries.',
      body: 'Use speech to text for meetings, find the exact words, identify speakers, and create a structured meeting summary on any device.',
      primary: 'Download Pretty Listener',
      secondary: 'See how it works',
      reassurance: 'No payment or card required',
    },
    outcomes: [
      { title: 'Searchable transcript', text: 'Return to the exact words instead of replaying the whole recording.' },
      { title: 'Speakers in context', text: 'Keep each voice clear, named, and easy to follow.' },
      { title: 'Summary and export', text: 'Collect decisions, tasks, questions, and risks in a useful format.' },
    ],
    workflow: {
      kicker: 'A calmer follow-up',
      title: 'From live conversation to something you can use',
      lead: 'You handle the conversation. Pretty Listener handles the structure.',
      steps: [
        { title: 'Record or upload', text: 'Use your microphone, share supported tab audio, or choose an existing media file.' },
        { title: 'Choose the processing workflow', text: 'Linux desktop can transcribe locally. Server processing appears only when it is configured for your account.' },
        { title: 'Review and act', text: 'Search the transcript, name speakers, create a summary, and export the result.' },
      ],
    },
    proof: {
      kicker: 'The conversation stays readable',
      title: 'See what was said while the meeting is still fresh',
      lead: 'Live progress, clear speaker roles, and search stay together in one focused workspace.',
      dialog: 'Product planning',
      recording: 'Listening · 18:42',
      search: 'Search in transcript',
      match: '2 of 4',
      self: 'You',
      remote: 'Maya',
      selfText: 'Let’s keep the first release focused on the recording flow.',
      remoteText: 'Agreed. I’ll confirm the launch checklist before Friday.',
      summaryTitle: 'Latest summary',
      summaryText: 'Decision: keep the first release focused. Action: Maya confirms the launch checklist by Friday.',
    },
    benefits: {
      kicker: 'Useful after the call',
      title: 'Less note-taking. More reliable follow-through.',
      items: [
        { title: 'Find the exact phrasing', text: 'Search a long conversation and move between every match.' },
        { title: 'Make speakers human', text: 'Rename participants and merge duplicate labels without changing the transcript.' },
        { title: 'Turn talk into next steps', text: 'Summaries separate decisions, actions, open questions, and risks.' },
        { title: 'Take the result with you', text: 'Export to text, Markdown, CSV, PDF, DOCX, or HTML.' },
      ],
    },
    useCases: {
      title: 'Built for conversations worth remembering',
      items: [
        { title: 'Meetings', text: 'Keep decisions and owners visible after everyone leaves the call.' },
        { title: 'Interviews', text: 'Return to a quote without scrubbing through an hour of audio.' },
        { title: 'Lectures and notes', text: 'Turn a permitted recording into a searchable study record.' },
      ],
    },
    platforms: {
      kicker: 'One account, every screen',
      title: 'Start in the browser. Continue on your phone or desktop.',
      text: 'Your dialogs, speakers, and summaries stay connected through the same account.',
      labels: ['Web', 'Android', 'iOS · Coming later', 'Linux desktop'],
    },
    privacy: {
      kicker: 'Privacy by clarity',
      title: 'You should know when audio leaves your device',
      text: 'Before processing, Pretty Listener shows whether audio stays on your device or uses an available server workflow. Recording starts only after your action and permission.',
      items: [
        { title: 'Temporary raw audio', text: 'Audio is retained only for processing and retry under the published retention policy.' },
        { title: 'Separate voiceprint consent', text: 'Speaker voiceprints stay off until you explicitly enable them, and consent can be withdrawn.' },
        { title: 'No hidden recording', text: 'Microphone and screen audio require visible platform permission and an active recording state.' },
      ],
      link: 'Read the privacy overview',
    },
    free: {
      kicker: 'Free to begin',
      title: 'Useful software does not need a checkout screen first',
      text: 'Download a verified app or open the web version. A free Pretty Listener account requires no payment details.',
      note: 'Current usage limits are always shown before they affect a recording.',
    },
    faq: {
      kicker: 'Straight answers',
      title: 'Before you press record',
      items: [
        { question: 'Is Pretty Listener free?', answer: 'The first release includes a free entitlement. It does not promise unlimited processing; current limits are shown inside the app.' },
        { question: 'What can the web app record?', answer: 'Microphone capture is supported. Tab or screen audio is available only in browsers that expose it after you approve screen sharing.' },
        { question: 'Where is transcription processed?', answer: 'The Linux desktop application supports local transcription. Server processing is shown only when that workflow is available and configured.' },
        { question: 'Is raw audio stored forever?', answer: 'No. Raw audio is temporary and follows the published retention policy for processing and retry.' },
        { question: 'Which interface languages are available?', answer: 'English, Russian, German, French, Italian, Spanish, and Portuguese.' },
        { question: 'Do I need to tell other participants?', answer: 'You are responsible for following applicable recording laws and informing participants where required.' },
      ],
    },
    final: {
      title: 'Keep the conversation. Skip the replay.',
      text: 'Open Pretty Listener and turn your next permitted recording into a result you can search, share, and act on.',
      primary: 'Choose a download',
    },
    footer: { tagline: 'Clear conversations, useful follow-through.', product: 'Product', legal: 'Privacy', terms: 'Terms', voiceprints: 'Voiceprints' },
    controls: { theme: 'Theme', language: 'Language', menu: 'Menu' },
  },
  ru: {
    meta: {
      title: 'Расшифровка аудио и встреч в текст — Pretty Listener',
      description: 'Транскрибация аудио, расшифровка встреч с разделением по спикерам, поиск по тексту и итоги в веб-, Android- и Linux-приложении.',
    },
    nav: { product: 'Продукт', workflow: 'Как это работает', privacy: 'Приватность', faq: 'Вопросы', signIn: 'Войти' },
    hero: {
      heading: 'Расшифровка аудио и встреч в текст',
      value: 'Разговоры превращаются в понятный текст и итоги.',
      body: 'Распознавайте речь, находите точные формулировки, разделяйте собеседников и готовьте протокол встречи на любом устройстве.',
      primary: 'Скачать Pretty Listener',
      secondary: 'Посмотреть, как это работает',
      reassurance: 'Без оплаты и банковской карты',
    },
    outcomes: [
      { title: 'Расшифровка с поиском', text: 'Возвращайтесь к точным словам, не переслушивая запись целиком.' },
      { title: 'Понятные собеседники', text: 'Каждый голос остается на своем месте и получает удобное имя.' },
      { title: 'Итоги и экспорт', text: 'Соберите решения, задачи, вопросы и риски в удобном формате.' },
    ],
    workflow: {
      kicker: 'Спокойнее после встречи',
      title: 'От живого разговора к результату, с которым можно работать',
      lead: 'Вы ведете разговор. Pretty Listener помогает сохранить его структуру.',
      steps: [
        { title: 'Запишите или загрузите', text: 'Используйте микрофон, поддерживаемый звук вкладки или выберите готовый медиафайл.' },
        { title: 'Выберите способ обработки', text: 'Приложение для Linux умеет распознавать речь локально. Серверная обработка показывается только после ее настройки.' },
        { title: 'Проверьте и действуйте', text: 'Найдите фразу, назовите собеседников, подготовьте итоги и экспортируйте результат.' },
      ],
    },
    proof: {
      kicker: 'Разговор остается читаемым',
      title: 'Посмотрите, что было сказано, пока встреча еще свежа в памяти',
      lead: 'Ход записи, роли собеседников и поиск собраны в одном спокойном рабочем пространстве.',
      dialog: 'Планирование продукта',
      recording: 'Слушаю · 18:42',
      search: 'Поиск по расшифровке',
      match: '2 из 4',
      self: 'Вы',
      remote: 'Майя',
      selfText: 'Давайте оставим первый релиз сфокусированным на сценарии записи.',
      remoteText: 'Согласна. Я проверю список запуска до пятницы.',
      summaryTitle: 'Последние итоги',
      summaryText: 'Решение: сфокусировать первый релиз. Задача: Майя проверяет список запуска до пятницы.',
    },
    benefits: {
      kicker: 'Полезно после звонка',
      title: 'Меньше ручных заметок. Надежнее следующие шаги.',
      items: [
        { title: 'Найдите точную формулировку', text: 'Ищите по длинному разговору и переходите между совпадениями.' },
        { title: 'Дайте голосам имена', text: 'Переименовывайте участников и объединяйте дубликаты, не меняя текст.' },
        { title: 'Превратите разговор в действия', text: 'Итоги разделяют решения, задачи, открытые вопросы и риски.' },
        { title: 'Заберите результат с собой', text: 'Экспортируйте в TXT, Markdown, CSV, PDF, DOCX или HTML.' },
      ],
    },
    useCases: {
      title: 'Для разговоров, к которым важно вернуться',
      items: [
        { title: 'Встречи', text: 'Сохраните решения и ответственных после завершения звонка.' },
        { title: 'Расшифровка интервью', text: 'Найдите цитату без перемотки часовой записи.' },
        { title: 'Лекции и заметки', text: 'Превратите разрешенную запись в материал с удобным поиском.' },
      ],
    },
    platforms: {
      kicker: 'Один аккаунт, все экраны',
      title: 'Начните в браузере. Продолжите на телефоне или компьютере.',
      text: 'Диалоги, собеседники и итоги связаны одной учетной записью.',
      labels: ['Веб', 'Android', 'iOS · Позже', 'Linux для компьютера'],
    },
    privacy: {
      kicker: 'Приватность без тумана',
      title: 'Вы должны знать, когда звук покидает устройство',
      text: 'Перед обработкой Pretty Listener показывает, останется ли аудио на устройстве или будет использован доступный серверный сценарий. Запись начинается только после вашего действия и разрешения.',
      items: [
        { title: 'Временное исходное аудио', text: 'Аудио хранится только для обработки и повтора согласно опубликованной политике хранения.' },
        { title: 'Отдельное согласие на голосовые отпечатки', text: 'Голосовые признаки выключены, пока вы явно не включите их; согласие можно отозвать.' },
        { title: 'Никакой скрытой записи', text: 'Микрофон и звук экрана требуют видимого системного разрешения и активного состояния записи.' },
      ],
      link: 'Открыть обзор приватности',
    },
    free: {
      kicker: 'Бесплатно для начала',
      title: 'Сначала результат, а не экран оплаты',
      text: 'Скачайте проверенное приложение или откройте веб-версию. Для бесплатной учетной записи Pretty Listener не нужны платежные данные.',
      note: 'Действующие лимиты всегда видны до того, как они повлияют на запись.',
    },
    faq: {
      kicker: 'Прямые ответы',
      title: 'До того, как нажать «Запись»',
      items: [
        { question: 'Pretty Listener бесплатен?', answer: 'Первая версия включает бесплатный тариф. Он не обещает безлимитную обработку; текущие лимиты видны в приложении.' },
        { question: 'Что умеет записывать веб-приложение?', answer: 'Микрофон поддерживается. Звук вкладки или экрана доступен только в браузерах, которые дают его после разрешения на демонстрацию.' },
        { question: 'Где выполняется распознавание речи?', answer: 'Приложение для Linux поддерживает локальную транскрибацию аудио. Серверная обработка отображается только после ее настройки.' },
        { question: 'Исходное аудио хранится навсегда?', answer: 'Нет. Оно временное и используется для обработки и повтора по опубликованной политике хранения.' },
        { question: 'Какие языки интерфейса доступны?', answer: 'Английский, русский, немецкий, французский, итальянский, испанский и португальский.' },
        { question: 'Нужно предупреждать участников?', answer: 'Вы отвечаете за соблюдение применимых правил записи и уведомление участников там, где это требуется.' },
      ],
    },
    final: {
      title: 'Сохраните разговор. Не тратьте время на переслушивание.',
      text: 'Откройте Pretty Listener и превратите следующую разрешенную запись в результат, который можно найти, отправить и использовать.',
      primary: 'Выбрать версию',
    },
    footer: { tagline: 'Понятные разговоры, полезные следующие шаги.', product: 'Продукт', legal: 'Приватность', terms: 'Условия', voiceprints: 'Голосовые отпечатки' },
    controls: { theme: 'Тема', language: 'Язык', menu: 'Меню' },
  },
  de: {
    meta: { title: 'Pretty Listener - Gespräche transkribieren und zusammenfassen', description: 'Gespräche aufnehmen oder hochladen, durchsuchen, Sprecher ordnen und auf jedem Gerät zusammenfassen.' },
    nav: { product: 'Produkt', workflow: 'So funktioniert es', privacy: 'Datenschutz', faq: 'FAQ', signIn: 'Anmelden' },
    hero: { heading: 'Meeting-Transkription und Audio als Text', value: 'Aus Gesprächen werden klare Transkripte und nützliche Zusammenfassungen.', body: 'Meetings aufnehmen, genaue Aussagen finden, Sprecher ordnen und auf jedem Gerät strukturierte Ergebnisse erhalten.', primary: 'Pretty Listener herunterladen', secondary: 'So funktioniert es', reassurance: 'Keine Zahlung oder Kreditkarte nötig' },
    outcomes: [
      { title: 'Durchsuchbares Transkript', text: 'Die genaue Aussage finden, ohne die gesamte Aufnahme abzuspielen.' },
      { title: 'Sprecher im Kontext', text: 'Jede Stimme bleibt klar, benannt und leicht zu verfolgen.' },
      { title: 'Zusammenfassung und Export', text: 'Entscheidungen, Aufgaben, Fragen und Risiken in einem nützlichen Format.' },
    ],
    workflow: { kicker: 'Entspanntere Nachbereitung', title: 'Vom Gespräch zu einem nutzbaren Ergebnis', lead: 'Sie führen das Gespräch. Pretty Listener bewahrt die Struktur.', steps: [
      { title: 'Aufnehmen oder hochladen', text: 'Mikrofon, unterstützten Tab-Ton oder eine vorhandene Mediendatei verwenden.' },
      { title: 'Verarbeitung wählen', text: 'Die Linux-App kann lokal transkribieren. Serververarbeitung erscheint nur, wenn sie eingerichtet ist.' },
      { title: 'Prüfen und handeln', text: 'Suchen, Sprecher benennen, zusammenfassen und exportieren.' },
    ] },
    proof: { kicker: 'Das Gespräch bleibt lesbar', title: 'Sehen, was gesagt wurde, solange das Meeting noch frisch ist', lead: 'Fortschritt, Sprecherrollen und Suche in einem ruhigen Arbeitsbereich.', dialog: 'Produktplanung', recording: 'Hört zu · 18:42', search: 'Im Transkript suchen', match: '2 von 4', self: 'Sie', remote: 'Maya', selfText: 'Konzentrieren wir das erste Release auf den Aufnahmeablauf.', remoteText: 'Einverstanden. Ich prüfe die Start-Checkliste bis Freitag.', summaryTitle: 'Neueste Zusammenfassung', summaryText: 'Entscheidung: erstes Release fokussieren. Aufgabe: Maya prüft die Start-Checkliste bis Freitag.' },
    benefits: { kicker: 'Nach dem Gespräch nützlich', title: 'Weniger Mitschreiben. Verlässlichere nächste Schritte.', items: [
      { title: 'Genaue Formulierung finden', text: 'Lange Gespräche durchsuchen und zwischen Treffern wechseln.' },
      { title: 'Sprecher verständlich machen', text: 'Teilnehmer umbenennen und doppelte Labels zusammenführen.' },
      { title: 'Aus Worten Schritte machen', text: 'Entscheidungen, Aufgaben, offene Fragen und Risiken trennen.' },
      { title: 'Ergebnis mitnehmen', text: 'Als TXT, Markdown, CSV, PDF, DOCX oder HTML exportieren.' },
    ] },
    useCases: { title: 'Für Gespräche, die man behalten möchte', items: [
      { title: 'Meetings', text: 'Entscheidungen und Verantwortliche nach dem Anruf sichtbar halten.' },
      { title: 'Interviews', text: 'Zitate finden, ohne eine Stunde Audio zu durchsuchen.' },
      { title: 'Vorlesungen und Notizen', text: 'Erlaubte Aufnahmen in durchsuchbare Lernunterlagen verwandeln.' },
    ] },
    platforms: { kicker: 'Ein Konto, jeder Bildschirm', title: 'Im Browser beginnen. Auf Smartphone oder Desktop fortsetzen.', text: 'Dialoge, Sprecher und Zusammenfassungen bleiben über dasselbe Konto verbunden.', labels: ['Web', 'Android', 'iOS · Später', 'Linux Desktop'] },
    privacy: { kicker: 'Datenschutz durch Klarheit', title: 'Sie sollten wissen, wann Audio das Gerät verlässt', text: 'Pretty Listener zeigt vor der Verarbeitung, ob Audio auf dem Gerät bleibt oder einen verfügbaren Serverablauf nutzt. Die Aufnahme startet nur nach Ihrer Aktion und Freigabe.', items: [
      { title: 'Temporäres Roh-Audio', text: 'Audio bleibt nur für Verarbeitung und Wiederholung gemäß veröffentlichter Aufbewahrungsrichtlinie.' },
      { title: 'Separate Voiceprint-Einwilligung', text: 'Voiceprints bleiben aus, bis Sie sie ausdrücklich aktivieren; die Einwilligung ist widerrufbar.' },
      { title: 'Keine versteckte Aufnahme', text: 'Mikrofon und Bildschirmton brauchen sichtbare Systemfreigaben und einen aktiven Aufnahmestatus.' },
    ], link: 'Datenschutzüberblick lesen' },
    free: { kicker: 'Kostenlos beginnen', title: 'Nützliche Software braucht nicht zuerst eine Kasse', text: 'Laden Sie eine geprüfte App herunter oder öffnen Sie die Web-Version. Für das kostenlose Konto sind keine Zahlungsdaten nötig.', note: 'Aktuelle Nutzungslimits sind sichtbar, bevor sie eine Aufnahme betreffen.' },
    faq: { kicker: 'Klare Antworten', title: 'Bevor Sie aufnehmen', items: [
      { question: 'Ist Pretty Listener kostenlos?', answer: 'Die erste Version enthält einen kostenlosen Zugang. Aktuelle Limits stehen in der App.' },
      { question: 'Was kann die Web-App aufnehmen?', answer: 'Das Mikrofon wird unterstützt. Tab- oder Bildschirmton hängt von Browser und Freigabe ab.' },
      { question: 'Wo erfolgt die Transkription?', answer: 'Die Linux-App unterstützt lokale Transkription. Serververarbeitung wird nur angezeigt, wenn sie eingerichtet ist.' },
      { question: 'Bleibt Roh-Audio dauerhaft gespeichert?', answer: 'Nein. Es ist temporär und folgt der veröffentlichten Aufbewahrungsrichtlinie.' },
      { question: 'Welche Oberflächensprachen gibt es?', answer: 'Englisch, Russisch, Deutsch, Französisch, Italienisch, Spanisch und Portugiesisch.' },
      { question: 'Muss ich Teilnehmer informieren?', answer: 'Sie sind für geltende Aufnahmeregeln und erforderliche Hinweise verantwortlich.' },
    ] },
    final: { title: 'Gespräch behalten. Wiederholung überspringen.', text: 'Machen Sie aus der nächsten erlaubten Aufnahme ein durchsuchbares, teilbares Ergebnis.', primary: 'Download auswählen' },
    footer: { tagline: 'Klare Gespräche, nützliche nächste Schritte.', product: 'Produkt', legal: 'Datenschutz', terms: 'Bedingungen', voiceprints: 'Voiceprints' },
    controls: { theme: 'Design', language: 'Sprache', menu: 'Menü' },
  },
  fr: {
    meta: { title: 'Pretty Listener - Transcrire et résumer les conversations', description: 'Enregistrez ou importez une conversation, recherchez le texte, organisez les intervenants et créez un résumé.' },
    nav: { product: 'Produit', workflow: 'Fonctionnement', privacy: 'Confidentialité', faq: 'FAQ', signIn: 'Se connecter' },
    hero: { heading: 'Transcription de réunions et audio en texte', value: 'Transformez les conversations en transcriptions claires et résumés utiles.', body: 'Enregistrez vos réunions, retrouvez les mots exacts, organisez les intervenants et obtenez un résumé structuré sur chaque appareil.', primary: 'Télécharger Pretty Listener', secondary: 'Voir le fonctionnement', reassurance: 'Aucun paiement ni carte bancaire' },
    outcomes: [
      { title: 'Transcription consultable', text: 'Retrouvez les mots exacts sans réécouter tout l’enregistrement.' },
      { title: 'Intervenants en contexte', text: 'Chaque voix reste claire, nommée et facile à suivre.' },
      { title: 'Résumé et export', text: 'Rassemblez décisions, tâches, questions et risques dans un format utile.' },
    ],
    workflow: { kicker: 'Un suivi plus serein', title: 'De la conversation à un résultat exploitable', lead: 'Vous menez la conversation. Pretty Listener en conserve la structure.', steps: [
      { title: 'Enregistrez ou importez', text: 'Utilisez le micro, l’audio d’un onglet compatible ou un fichier existant.' },
      { title: 'Choisissez le traitement', text: 'L’application Linux peut transcrire localement. Le traitement serveur apparaît uniquement lorsqu’il est configuré.' },
      { title: 'Relisez et agissez', text: 'Recherchez, nommez les intervenants, résumez et exportez.' },
    ] },
    proof: { kicker: 'La conversation reste lisible', title: 'Voyez ce qui a été dit pendant que la réunion est encore fraîche', lead: 'Progression, rôles et recherche réunis dans un espace calme.', dialog: 'Planification produit', recording: 'Écoute · 18:42', search: 'Rechercher dans la transcription', match: '2 sur 4', self: 'Vous', remote: 'Maya', selfText: 'Gardons la première version centrée sur l’enregistrement.', remoteText: 'D’accord. Je vérifierai la liste de lancement avant vendredi.', summaryTitle: 'Dernier résumé', summaryText: 'Décision : concentrer la première version. Action : Maya vérifie la liste avant vendredi.' },
    benefits: { kicker: 'Utile après l’appel', title: 'Moins de notes. Un suivi plus fiable.', items: [
      { title: 'Retrouvez la formulation exacte', text: 'Recherchez dans une longue conversation et parcourez les résultats.' },
      { title: 'Donnez un nom aux voix', text: 'Renommez les participants et fusionnez les doublons.' },
      { title: 'Transformez les paroles en actions', text: 'Séparez décisions, tâches, questions ouvertes et risques.' },
      { title: 'Emportez le résultat', text: 'Exportez en TXT, Markdown, CSV, PDF, DOCX ou HTML.' },
    ] },
    useCases: { title: 'Pour les conversations qui méritent d’être conservées', items: [
      { title: 'Réunions', text: 'Gardez les décisions et responsables visibles après l’appel.' },
      { title: 'Entretiens', text: 'Retrouvez une citation sans parcourir une heure d’audio.' },
      { title: 'Cours et notes', text: 'Transformez un enregistrement autorisé en support consultable.' },
    ] },
    platforms: { kicker: 'Un compte, tous les écrans', title: 'Commencez dans le navigateur. Continuez sur mobile ou desktop.', text: 'Dialogues, intervenants et résumés restent liés au même compte.', labels: ['Web', 'Android', 'iOS · Plus tard', 'Bureau Linux'] },
    privacy: { kicker: 'La clarté au service de la confidentialité', title: 'Vous devez savoir quand l’audio quitte votre appareil', text: 'Pretty Listener indique si l’audio reste sur l’appareil ou utilise un traitement serveur disponible. Rien ne démarre sans votre action et votre autorisation.', items: [
      { title: 'Audio brut temporaire', text: 'L’audio est conservé uniquement pour le traitement et les nouvelles tentatives selon la politique publiée.' },
      { title: 'Consentement voiceprint séparé', text: 'Les empreintes vocales restent désactivées jusqu’à votre accord explicite, révocable.' },
      { title: 'Aucun enregistrement caché', text: 'Micro et audio d’écran exigent une autorisation visible et un état actif.' },
    ], link: 'Lire l’aperçu de confidentialité' },
    free: { kicker: 'Commencez gratuitement', title: 'Un logiciel utile ne devrait pas commencer par le paiement', text: 'Téléchargez une application vérifiée ou ouvrez la version web. Le compte gratuit ne demande aucune coordonnée bancaire.', note: 'Les limites actuelles sont visibles avant d’affecter un enregistrement.' },
    faq: { kicker: 'Réponses directes', title: 'Avant d’enregistrer', items: [
      { question: 'Pretty Listener est-il gratuit ?', answer: 'La première version comprend un accès gratuit. Les limites actuelles sont affichées dans l’application.' },
      { question: 'Que peut enregistrer l’application web ?', answer: 'Le micro est pris en charge. L’audio d’onglet ou d’écran dépend du navigateur et de votre autorisation.' },
      { question: 'Où se fait la transcription ?', answer: 'L’application Linux prend en charge la transcription locale. Le traitement serveur est affiché uniquement s’il est configuré.' },
      { question: 'L’audio brut est-il conservé ?', answer: 'Non durablement. Il est temporaire selon la politique de conservation publiée.' },
      { question: 'Quelles langues sont disponibles ?', answer: 'Anglais, russe, allemand, français, italien, espagnol et portugais.' },
      { question: 'Dois-je informer les participants ?', answer: 'Vous devez respecter les lois applicables et informer les participants lorsque nécessaire.' },
    ] },
    final: { title: 'Gardez la conversation. Évitez de tout réécouter.', text: 'Transformez votre prochain enregistrement autorisé en résultat consultable et partageable.', primary: 'Choisir un téléchargement' },
    footer: { tagline: 'Des conversations claires, un suivi utile.', product: 'Produit', legal: 'Confidentialité', terms: 'Conditions', voiceprints: 'Voiceprints' },
    controls: { theme: 'Thème', language: 'Langue', menu: 'Menu' },
  },
  it: {
    meta: { title: 'Pretty Listener - Trascrivi e riassumi le conversazioni', description: 'Registra o carica una conversazione, cerca nel testo, organizza i parlanti e crea un riepilogo.' },
    nav: { product: 'Prodotto', workflow: 'Come funziona', privacy: 'Privacy', faq: 'FAQ', signIn: 'Accedi' },
    hero: { heading: 'Trascrizione di riunioni e audio in testo', value: 'Trasforma le conversazioni in trascrizioni chiare e riepiloghi utili.', body: 'Registra riunioni, trova le parole esatte, organizza i parlanti e ottieni un riepilogo strutturato su ogni dispositivo.', primary: 'Scarica Pretty Listener', secondary: 'Scopri come funziona', reassurance: 'Nessun pagamento o carta richiesta' },
    outcomes: [
      { title: 'Trascrizione ricercabile', text: 'Trova le parole esatte senza riascoltare tutta la registrazione.' },
      { title: 'Parlanti nel contesto', text: 'Ogni voce rimane chiara, nominata e facile da seguire.' },
      { title: 'Riepilogo ed esportazione', text: 'Raccogli decisioni, attività, domande e rischi in un formato utile.' },
    ],
    workflow: { kicker: 'Un seguito più semplice', title: 'Dalla conversazione a un risultato utilizzabile', lead: 'Tu gestisci la conversazione. Pretty Listener ne mantiene la struttura.', steps: [
      { title: 'Registra o carica', text: 'Usa il microfono, l’audio di una scheda supportata o un file esistente.' },
      { title: 'Scegli l’elaborazione', text: 'L’app Linux può trascrivere localmente. L’elaborazione server appare solo quando è configurata.' },
      { title: 'Rivedi e agisci', text: 'Cerca, nomina i parlanti, crea un riepilogo ed esporta.' },
    ] },
    proof: { kicker: 'La conversazione resta leggibile', title: 'Vedi cosa è stato detto mentre la riunione è ancora fresca', lead: 'Avanzamento, ruoli e ricerca in un unico spazio concentrato.', dialog: 'Pianificazione prodotto', recording: 'In ascolto · 18:42', search: 'Cerca nella trascrizione', match: '2 di 4', self: 'Tu', remote: 'Maya', selfText: 'Manteniamo la prima versione concentrata sul flusso di registrazione.', remoteText: 'D’accordo. Verificherò la checklist di lancio entro venerdì.', summaryTitle: 'Ultimo riepilogo', summaryText: 'Decisione: prima versione focalizzata. Attività: Maya verifica la checklist entro venerdì.' },
    benefits: { kicker: 'Utile dopo la chiamata', title: 'Meno appunti. Azioni più affidabili.', items: [
      { title: 'Trova la frase esatta', text: 'Cerca in una lunga conversazione e passa tra i risultati.' },
      { title: 'Dai un nome alle voci', text: 'Rinomina i partecipanti e unisci le etichette duplicate.' },
      { title: 'Trasforma parole in azioni', text: 'Separa decisioni, attività, domande aperte e rischi.' },
      { title: 'Porta con te il risultato', text: 'Esporta in TXT, Markdown, CSV, PDF, DOCX o HTML.' },
    ] },
    useCases: { title: 'Per conversazioni che vale la pena ricordare', items: [
      { title: 'Riunioni', text: 'Mantieni visibili decisioni e responsabili dopo la chiamata.' },
      { title: 'Interviste', text: 'Trova una citazione senza scorrere un’ora di audio.' },
      { title: 'Lezioni e appunti', text: 'Trasforma una registrazione autorizzata in materiale ricercabile.' },
    ] },
    platforms: { kicker: 'Un account, ogni schermo', title: 'Inizia nel browser. Continua su telefono o desktop.', text: 'Dialoghi, parlanti e riepiloghi rimangono collegati allo stesso account.', labels: ['Web', 'Android', 'iOS · Più avanti', 'Desktop Linux'] },
    privacy: { kicker: 'Privacy con chiarezza', title: 'Devi sapere quando l’audio lascia il dispositivo', text: 'Pretty Listener mostra se l’audio resta sul dispositivo o usa un flusso server disponibile. La registrazione parte solo dopo la tua azione e autorizzazione.', items: [
      { title: 'Audio grezzo temporaneo', text: 'L’audio resta solo per elaborazione e tentativi secondo la policy pubblicata.' },
      { title: 'Consenso voiceprint separato', text: 'Le impronte vocali restano disattivate finché non le abiliti esplicitamente; il consenso è revocabile.' },
      { title: 'Nessuna registrazione nascosta', text: 'Microfono e audio schermo richiedono permessi visibili e stato attivo.' },
    ], link: 'Leggi la panoramica privacy' },
    free: { kicker: 'Inizia gratis', title: 'Un software utile non deve iniziare dal pagamento', text: 'Scarica un’app verificata o apri la versione web. L’account gratuito non richiede dati di pagamento.', note: 'I limiti correnti sono visibili prima di influire su una registrazione.' },
    faq: { kicker: 'Risposte dirette', title: 'Prima di registrare', items: [
      { question: 'Pretty Listener è gratuito?', answer: 'La prima versione include un accesso gratuito. I limiti correnti sono mostrati nell’app.' },
      { question: 'Cosa può registrare l’app web?', answer: 'Il microfono è supportato. Audio di scheda o schermo dipende dal browser e dal permesso.' },
      { question: 'Dove viene elaborata la trascrizione?', answer: 'L’app Linux supporta la trascrizione locale. L’elaborazione server è mostrata solo quando è configurata.' },
      { question: 'L’audio grezzo resta memorizzato?', answer: 'Non in modo permanente. Segue la policy di conservazione pubblicata.' },
      { question: 'Quali lingue sono disponibili?', answer: 'Inglese, russo, tedesco, francese, italiano, spagnolo e portoghese.' },
      { question: 'Devo informare i partecipanti?', answer: 'Sei responsabile del rispetto delle leggi e degli avvisi richiesti.' },
    ] },
    final: { title: 'Conserva la conversazione. Evita di riascoltarla.', text: 'Trasforma la prossima registrazione autorizzata in un risultato ricercabile e condivisibile.', primary: 'Scegli un download' },
    footer: { tagline: 'Conversazioni chiare, seguito utile.', product: 'Prodotto', legal: 'Privacy', terms: 'Termini', voiceprints: 'Voiceprints' },
    controls: { theme: 'Tema', language: 'Lingua', menu: 'Menu' },
  },
  es: {
    meta: { title: 'Pretty Listener - Transcribe y resume conversaciones', description: 'Graba o sube una conversación, busca en el texto, organiza hablantes y crea un resumen.' },
    nav: { product: 'Producto', workflow: 'Cómo funciona', privacy: 'Privacidad', faq: 'Preguntas', signIn: 'Entrar' },
    hero: { heading: 'Transcripción de reuniones y audio a texto', value: 'Convierte conversaciones en transcripciones claras y resúmenes útiles.', body: 'Graba reuniones, encuentra las palabras exactas, organiza hablantes y recibe un resumen estructurado en cualquier dispositivo.', primary: 'Descargar Pretty Listener', secondary: 'Ver cómo funciona', reassurance: 'Sin pago ni tarjeta' },
    outcomes: [
      { title: 'Transcripción con búsqueda', text: 'Vuelve a las palabras exactas sin reproducir toda la grabación.' },
      { title: 'Hablantes en contexto', text: 'Cada voz queda clara, nombrada y fácil de seguir.' },
      { title: 'Resumen y exportación', text: 'Reúne decisiones, tareas, preguntas y riesgos en un formato útil.' },
    ],
    workflow: { kicker: 'Un seguimiento más tranquilo', title: 'De la conversación a un resultado útil', lead: 'Tú llevas la conversación. Pretty Listener conserva la estructura.', steps: [
      { title: 'Graba o sube', text: 'Usa el micrófono, audio de pestaña compatible o un archivo existente.' },
      { title: 'Elige el procesamiento', text: 'La aplicación Linux puede transcribir localmente. El procesamiento del servidor aparece solo cuando está configurado.' },
      { title: 'Revisa y actúa', text: 'Busca, nombra hablantes, crea un resumen y exporta.' },
    ] },
    proof: { kicker: 'La conversación sigue legible', title: 'Mira qué se dijo mientras la reunión sigue fresca', lead: 'Progreso, roles y búsqueda en un solo espacio de trabajo.', dialog: 'Planificación del producto', recording: 'Escuchando · 18:42', search: 'Buscar en la transcripción', match: '2 de 4', self: 'Tú', remote: 'Maya', selfText: 'Mantengamos la primera versión centrada en el flujo de grabación.', remoteText: 'De acuerdo. Confirmaré la lista de lanzamiento antes del viernes.', summaryTitle: 'Último resumen', summaryText: 'Decisión: centrar la primera versión. Acción: Maya confirma la lista antes del viernes.' },
    benefits: { kicker: 'Útil después de la llamada', title: 'Menos notas. Un seguimiento más fiable.', items: [
      { title: 'Encuentra la frase exacta', text: 'Busca en conversaciones largas y recorre cada coincidencia.' },
      { title: 'Pon nombre a las voces', text: 'Renombra participantes y combina etiquetas duplicadas.' },
      { title: 'Convierte palabras en acciones', text: 'Separa decisiones, tareas, preguntas abiertas y riesgos.' },
      { title: 'Lleva el resultado contigo', text: 'Exporta a TXT, Markdown, CSV, PDF, DOCX o HTML.' },
    ] },
    useCases: { title: 'Para conversaciones que merece la pena recordar', items: [
      { title: 'Reuniones', text: 'Mantén visibles las decisiones y responsables después de la llamada.' },
      { title: 'Entrevistas', text: 'Encuentra una cita sin recorrer una hora de audio.' },
      { title: 'Clases y notas', text: 'Convierte una grabación autorizada en material con búsqueda.' },
    ] },
    platforms: { kicker: 'Una cuenta, todas las pantallas', title: 'Empieza en el navegador. Sigue en el móvil o desktop.', text: 'Diálogos, hablantes y resúmenes siguen conectados en la misma cuenta.', labels: ['Web', 'Android', 'iOS · Más adelante', 'Escritorio Linux'] },
    privacy: { kicker: 'Privacidad con claridad', title: 'Debes saber cuándo el audio sale del dispositivo', text: 'Pretty Listener muestra si el audio permanece en el dispositivo o usa un flujo de servidor disponible. Solo empieza después de tu acción y permiso.', items: [
      { title: 'Audio original temporal', text: 'El audio se conserva solo para procesar y reintentar según la política publicada.' },
      { title: 'Consentimiento voiceprint separado', text: 'Las huellas de voz permanecen desactivadas hasta que las habilitas; puedes retirar el consentimiento.' },
      { title: 'Sin grabación oculta', text: 'Micrófono y audio de pantalla requieren permiso visible y estado activo.' },
    ], link: 'Leer el resumen de privacidad' },
    free: { kicker: 'Empieza gratis', title: 'El software útil no necesita empezar por el pago', text: 'Descarga una aplicación verificada o abre la versión web. La cuenta gratuita no requiere datos de pago.', note: 'Los límites actuales aparecen antes de afectar una grabación.' },
    faq: { kicker: 'Respuestas directas', title: 'Antes de grabar', items: [
      { question: '¿Pretty Listener es gratis?', answer: 'La primera versión incluye acceso gratuito. Los límites actuales se muestran en la aplicación.' },
      { question: '¿Qué puede grabar la aplicación web?', answer: 'El micrófono está disponible. El audio de pestaña o pantalla depende del navegador y del permiso.' },
      { question: '¿Dónde se procesa la transcripción?', answer: 'La aplicación Linux admite transcripción local. El procesamiento del servidor solo aparece cuando está configurado.' },
      { question: '¿Se guarda siempre el audio original?', answer: 'No. Es temporal y sigue la política de conservación publicada.' },
      { question: '¿Qué idiomas hay?', answer: 'Inglés, ruso, alemán, francés, italiano, español y portugués.' },
      { question: '¿Debo informar a los participantes?', answer: 'Eres responsable de cumplir las normas de grabación y avisar cuando sea necesario.' },
    ] },
    final: { title: 'Conserva la conversación. Evita volver a escucharla.', text: 'Convierte tu próxima grabación autorizada en un resultado que puedas buscar y compartir.', primary: 'Elegir una descarga' },
    footer: { tagline: 'Conversaciones claras, seguimiento útil.', product: 'Producto', legal: 'Privacidad', terms: 'Términos', voiceprints: 'Voiceprints' },
    controls: { theme: 'Tema', language: 'Idioma', menu: 'Menú' },
  },
  pt: {
    meta: { title: 'Pretty Listener - Transcreva e resuma conversas', description: 'Grave ou envie uma conversa, pesquise o texto, organize falantes e crie um resumo.' },
    nav: { product: 'Produto', workflow: 'Como funciona', privacy: 'Privacidade', faq: 'FAQ', signIn: 'Entrar' },
    hero: { heading: 'Transcrição de reuniões e áudio em texto', value: 'Transforme conversas em transcrições claras e resumos úteis.', body: 'Grave reuniões, encontre as palavras exatas, organize falantes e receba um resumo estruturado em qualquer dispositivo.', primary: 'Baixar Pretty Listener', secondary: 'Ver como funciona', reassurance: 'Sem pagamento ou cartão' },
    outcomes: [
      { title: 'Transcrição pesquisável', text: 'Volte às palavras exatas sem ouvir toda a gravação.' },
      { title: 'Falantes em contexto', text: 'Cada voz fica clara, nomeada e fácil de acompanhar.' },
      { title: 'Resumo e exportação', text: 'Reúna decisões, tarefas, perguntas e riscos num formato útil.' },
    ],
    workflow: { kicker: 'Um acompanhamento mais tranquilo', title: 'Da conversa a um resultado útil', lead: 'Você conduz a conversa. Pretty Listener preserva a estrutura.', steps: [
      { title: 'Grave ou envie', text: 'Use o microfone, áudio de uma aba compatível ou um arquivo existente.' },
      { title: 'Escolha o processamento', text: 'O aplicativo Linux pode transcrever localmente. O processamento no servidor aparece apenas quando está configurado.' },
      { title: 'Revise e aja', text: 'Pesquise, nomeie falantes, crie um resumo e exporte.' },
    ] },
    proof: { kicker: 'A conversa continua legível', title: 'Veja o que foi dito enquanto a reunião ainda está fresca', lead: 'Progresso, papéis e pesquisa no mesmo espaço de trabalho.', dialog: 'Planejamento do produto', recording: 'Ouvindo · 18:42', search: 'Pesquisar na transcrição', match: '2 de 4', self: 'Você', remote: 'Maya', selfText: 'Vamos manter a primeira versão focada no fluxo de gravação.', remoteText: 'Combinado. Confirmarei a lista de lançamento até sexta-feira.', summaryTitle: 'Resumo mais recente', summaryText: 'Decisão: focar a primeira versão. Ação: Maya confirma a lista até sexta-feira.' },
    benefits: { kicker: 'Útil depois da chamada', title: 'Menos anotações. Próximos passos mais confiáveis.', items: [
      { title: 'Encontre a frase exata', text: 'Pesquise conversas longas e navegue entre resultados.' },
      { title: 'Dê nome às vozes', text: 'Renomeie participantes e una rótulos duplicados.' },
      { title: 'Transforme fala em ação', text: 'Separe decisões, tarefas, perguntas abertas e riscos.' },
      { title: 'Leve o resultado', text: 'Exporte para TXT, Markdown, CSV, PDF, DOCX ou HTML.' },
    ] },
    useCases: { title: 'Para conversas que vale lembrar', items: [
      { title: 'Reuniões', text: 'Mantenha decisões e responsáveis visíveis depois da chamada.' },
      { title: 'Entrevistas', text: 'Encontre uma citação sem percorrer uma hora de áudio.' },
      { title: 'Aulas e notas', text: 'Transforme uma gravação autorizada em material pesquisável.' },
    ] },
    platforms: { kicker: 'Uma conta, todas as telas', title: 'Comece no navegador. Continue no celular ou desktop.', text: 'Diálogos, falantes e resumos ficam conectados pela mesma conta.', labels: ['Web', 'Android', 'iOS · Mais tarde', 'Desktop Linux'] },
    privacy: { kicker: 'Privacidade com clareza', title: 'Você deve saber quando o áudio sai do dispositivo', text: 'Pretty Listener mostra se o áudio fica no dispositivo ou usa um fluxo de servidor disponível. A gravação só começa após sua ação e permissão.', items: [
      { title: 'Áudio bruto temporário', text: 'O áudio fica apenas para processamento e novas tentativas conforme a política publicada.' },
      { title: 'Consentimento voiceprint separado', text: 'As impressões de voz ficam desligadas até você ativá-las; o consentimento pode ser retirado.' },
      { title: 'Sem gravação oculta', text: 'Microfone e áudio da tela exigem permissão visível e estado ativo.' },
    ], link: 'Ler visão geral de privacidade' },
    free: { kicker: 'Comece grátis', title: 'Software útil não precisa começar pelo pagamento', text: 'Baixe um aplicativo verificado ou abra a versão web. A conta gratuita não exige dados de pagamento.', note: 'Os limites atuais aparecem antes de afetar uma gravação.' },
    faq: { kicker: 'Respostas diretas', title: 'Antes de gravar', items: [
      { question: 'Pretty Listener é gratuito?', answer: 'A primeira versão inclui acesso gratuito. Os limites atuais aparecem no aplicativo.' },
      { question: 'O que o aplicativo web grava?', answer: 'O microfone é suportado. Áudio de aba ou tela depende do navegador e da permissão.' },
      { question: 'Onde a transcrição é processada?', answer: 'O aplicativo Linux suporta transcrição local. O processamento no servidor só aparece quando está configurado.' },
      { question: 'O áudio bruto fica guardado?', answer: 'Não permanentemente. Ele segue a política de retenção publicada.' },
      { question: 'Quais idiomas estão disponíveis?', answer: 'Inglês, russo, alemão, francês, italiano, espanhol e português.' },
      { question: 'Preciso avisar os participantes?', answer: 'Você é responsável por cumprir as leis de gravação e avisar quando necessário.' },
    ] },
    final: { title: 'Guarde a conversa. Evite ouvir tudo de novo.', text: 'Transforme a próxima gravação autorizada num resultado pesquisável e compartilhável.', primary: 'Escolher um download' },
    footer: { tagline: 'Conversas claras, acompanhamento útil.', product: 'Produto', legal: 'Privacidade', terms: 'Termos', voiceprints: 'Voiceprints' },
    controls: { theme: 'Tema', language: 'Idioma', menu: 'Menu' },
  },
};

export function isLocale(value: string | undefined): value is Locale {
  return locales.includes(value as Locale);
}

type UiLabels = {
  skip: string;
  productPreview: string;
  addDialog: string;
  audioActivity: string;
  continue: string;
  outcomes: string;
  primaryNavigation: string;
  mobileNavigation: string;
  projectStatus: string;
  status: string;
  footerNote: string;
};

export const uiLabels: Record<Locale, UiLabels> = {
  en: {
    skip: 'Skip to content',
    productPreview: 'Pretty Listener product preview',
    addDialog: 'Add dialog',
    audioActivity: 'Audio activity',
    continue: 'Continue',
    outcomes: 'Product outcomes',
    primaryNavigation: 'Primary navigation',
    mobileNavigation: 'Mobile navigation',
    projectStatus: 'Project status',
    status: 'Free software · Web and desktop preview',
    footerNote: 'Built for conversations worth keeping.',
  },
  ru: {
    skip: 'Перейти к содержанию',
    productPreview: 'Предварительный вид Pretty Listener',
    addDialog: 'Добавить диалог',
    audioActivity: 'Уровень аудио',
    continue: 'Продолжить',
    outcomes: 'Результаты работы',
    primaryNavigation: 'Основная навигация',
    mobileNavigation: 'Мобильная навигация',
    projectStatus: 'Статус проекта',
    status: 'Бесплатное ПО · Веб- и компьютерная версия',
    footerNote: 'Для разговоров, которые стоит сохранить.',
  },
  de: {
    skip: 'Zum Inhalt springen',
    productPreview: 'Pretty Listener Produktvorschau',
    addDialog: 'Dialog hinzufügen',
    audioActivity: 'Audioaktivität',
    continue: 'Weiter',
    outcomes: 'Produktergebnisse',
    primaryNavigation: 'Hauptnavigation',
    mobileNavigation: 'Mobile Navigation',
    projectStatus: 'Projektstatus',
    status: 'Kostenlose Software · Web- und Desktop-Vorschau',
    footerNote: 'Für Gespräche, die es wert sind, bewahrt zu werden.',
  },
  fr: {
    skip: 'Aller au contenu',
    productPreview: 'Aperçu du produit Pretty Listener',
    addDialog: 'Ajouter un dialogue',
    audioActivity: 'Activité audio',
    continue: 'Continuer',
    outcomes: 'Résultats du produit',
    primaryNavigation: 'Navigation principale',
    mobileNavigation: 'Navigation mobile',
    projectStatus: 'Statut du projet',
    status: 'Logiciel gratuit · Aperçu web et desktop',
    footerNote: 'Conçu pour les conversations qui méritent d’être conservées.',
  },
  it: {
    skip: 'Vai al contenuto',
    productPreview: 'Anteprima del prodotto Pretty Listener',
    addDialog: 'Aggiungi dialogo',
    audioActivity: 'Attività audio',
    continue: 'Continua',
    outcomes: 'Risultati del prodotto',
    primaryNavigation: 'Navigazione principale',
    mobileNavigation: 'Navigazione mobile',
    projectStatus: 'Stato del progetto',
    status: 'Software gratuito · Anteprima web e desktop',
    footerNote: 'Per le conversazioni che vale la pena conservare.',
  },
  es: {
    skip: 'Ir al contenido',
    productPreview: 'Vista previa de Pretty Listener',
    addDialog: 'Añadir diálogo',
    audioActivity: 'Actividad de audio',
    continue: 'Continuar',
    outcomes: 'Resultados del producto',
    primaryNavigation: 'Navegación principal',
    mobileNavigation: 'Navegación móvil',
    projectStatus: 'Estado del proyecto',
    status: 'Software gratuito · Vista previa web y de escritorio',
    footerNote: 'Para conversaciones que merece la pena conservar.',
  },
  pt: {
    skip: 'Ir para o conteúdo',
    productPreview: 'Prévia do Pretty Listener',
    addDialog: 'Adicionar diálogo',
    audioActivity: 'Atividade de áudio',
    continue: 'Continuar',
    outcomes: 'Resultados do produto',
    primaryNavigation: 'Navegação principal',
    mobileNavigation: 'Navegação móvel',
    projectStatus: 'Estado do projeto',
    status: 'Software gratuito · Prévia web e desktop',
    footerNote: 'Para conversas que vale a pena guardar.',
  },
};

type DownloadCopy = {
  nav: string;
  kicker: string;
  title: string;
  text: string;
  androidTitle: string;
  androidText: string;
  linuxTitle: string;
  linuxText: string;
  apk: string;
  deb: string;
  appImage: string;
  checksum: string;
  verified: string;
  unavailableTitle: string;
  unavailableText: string;
  otherTitle: string;
  otherText: string;
};

export const downloadLabels: Record<Locale, DownloadCopy> = {
  en: {
    nav: 'Downloads',
    kicker: 'Install Pretty Listener',
    title: 'Take it beyond the browser',
    text: 'Download verified builds for Android and Linux. The web app remains available without installation.',
    androidTitle: 'Android',
    androidText: 'Universal APK for Android 7.0 and newer.',
    linuxTitle: 'Linux desktop',
    linuxText: 'Native x86_64 desktop application with local transcription.',
    apk: 'Download APK',
    deb: 'Download DEB',
    appImage: 'Download AppImage',
    checksum: 'SHA-256 checksums',
    verified: 'Tested release',
    unavailableTitle: 'Signed downloads are being prepared',
    unavailableText: 'No older build is offered as the current release. Use the web app while version-aligned signed packages complete validation.',
    otherTitle: 'Windows and macOS',
    otherText: 'Native signed builds require their respective platform runners and are not published yet.',
  },
  ru: {
    nav: 'Скачать',
    kicker: 'Установить Pretty Listener',
    title: 'Работайте не только в браузере',
    text: 'Скачайте проверенные сборки для Android и Linux. Веб-версия по-прежнему работает без установки.',
    androidTitle: 'Android',
    androidText: 'Универсальный APK для Android 7.0 и новее.',
    linuxTitle: 'Приложение для Linux',
    linuxText: 'Нативное x86_64-приложение с локальным распознаванием.',
    apk: 'Скачать APK',
    deb: 'Скачать DEB',
    appImage: 'Скачать AppImage',
    checksum: 'Контрольные суммы SHA-256',
    verified: 'Сборка проверена',
    unavailableTitle: 'Подписанные сборки готовятся',
    unavailableText: 'Старые файлы не выдаются за текущий релиз. Пока подписанные пакеты актуальной версии проходят проверку, используйте веб-приложение.',
    otherTitle: 'Windows и macOS',
    otherText: 'Для подписанных сборок нужны отдельные сборочные среды этих платформ; файлы пока не опубликованы.',
  },
  de: {
    nav: 'Downloads', kicker: 'Pretty Listener installieren', title: 'Mehr als nur die Browser-Version',
    text: 'Geprüfte Builds für Android und Linux herunterladen. Die Web-App bleibt ohne Installation verfügbar.',
    androidTitle: 'Android', androidText: 'Universelle APK für Android 7.0 und neuer.',
    linuxTitle: 'Linux Desktop', linuxText: 'Native x86_64-Anwendung mit lokaler Transkription.',
    apk: 'APK herunterladen', deb: 'DEB herunterladen', appImage: 'AppImage herunterladen',
    checksum: 'SHA-256-Prüfsummen', verified: 'Geprüfter Build', otherTitle: 'Windows und macOS',
    unavailableTitle: 'Signierte Downloads werden vorbereitet',
    unavailableText: 'Ältere Builds werden nicht als aktuelle Version angeboten. Bis die signierten Pakete geprüft sind, steht die Web-App bereit.',
    otherText: 'Native signierte Builds benötigen die jeweiligen Plattform-Runner und sind noch nicht veröffentlicht.',
  },
  fr: {
    nav: 'Télécharger', kicker: 'Installer Pretty Listener', title: 'Au-delà du navigateur',
    text: 'Téléchargez les versions vérifiées pour Android et Linux. L’application web reste accessible sans installation.',
    androidTitle: 'Android', androidText: 'APK universel pour Android 7.0 et versions ultérieures.',
    linuxTitle: 'Bureau Linux', linuxText: 'Application x86_64 native avec transcription locale.',
    apk: 'Télécharger l’APK', deb: 'Télécharger le DEB', appImage: 'Télécharger l’AppImage',
    checksum: 'Sommes SHA-256', verified: 'Version vérifiée', otherTitle: 'Windows et macOS',
    unavailableTitle: 'Les téléchargements signés sont en préparation',
    unavailableText: 'Aucune ancienne version n’est présentée comme actuelle. Utilisez l’application web pendant la validation des paquets signés.',
    otherText: 'Les versions natives signées exigent leurs runners de plateforme et ne sont pas encore publiées.',
  },
  it: {
    nav: 'Download', kicker: 'Installa Pretty Listener', title: 'Oltre il browser',
    text: 'Scarica le build verificate per Android e Linux. L’app web resta disponibile senza installazione.',
    androidTitle: 'Android', androidText: 'APK universale per Android 7.0 e successivi.',
    linuxTitle: 'Desktop Linux', linuxText: 'Applicazione x86_64 nativa con trascrizione locale.',
    apk: 'Scarica APK', deb: 'Scarica DEB', appImage: 'Scarica AppImage', checksum: 'Checksum SHA-256',
    verified: 'Build verificata', otherTitle: 'Windows e macOS',
    unavailableTitle: 'I download firmati sono in preparazione',
    unavailableText: 'Le build precedenti non vengono offerte come release corrente. Usa l’app web durante la verifica dei pacchetti firmati.',
    otherText: 'Le build native firmate richiedono i rispettivi runner di piattaforma e non sono ancora pubblicate.',
  },
  es: {
    nav: 'Descargas', kicker: 'Instala Pretty Listener', title: 'Más allá del navegador',
    text: 'Descarga compilaciones verificadas para Android y Linux. La aplicación web sigue disponible sin instalación.',
    androidTitle: 'Android', androidText: 'APK universal para Android 7.0 o posterior.',
    linuxTitle: 'Escritorio Linux', linuxText: 'Aplicación x86_64 nativa con transcripción local.',
    apk: 'Descargar APK', deb: 'Descargar DEB', appImage: 'Descargar AppImage', checksum: 'Sumas SHA-256',
    verified: 'Compilación verificada', otherTitle: 'Windows y macOS',
    unavailableTitle: 'Las descargas firmadas se están preparando',
    unavailableText: 'Las compilaciones anteriores no se ofrecen como versión actual. Usa la aplicación web mientras se validan los paquetes firmados.',
    otherText: 'Las compilaciones nativas firmadas requieren sus runners de plataforma y aún no están publicadas.',
  },
  pt: {
    nav: 'Downloads', kicker: 'Instale o Pretty Listener', title: 'Além do navegador',
    text: 'Baixe versões verificadas para Android e Linux. O aplicativo web continua disponível sem instalação.',
    androidTitle: 'Android', androidText: 'APK universal para Android 7.0 ou superior.',
    linuxTitle: 'Desktop Linux', linuxText: 'Aplicativo x86_64 nativo com transcrição local.',
    apk: 'Baixar APK', deb: 'Baixar DEB', appImage: 'Baixar AppImage', checksum: 'Somas SHA-256',
    verified: 'Versão verificada', otherTitle: 'Windows e macOS',
    unavailableTitle: 'Os downloads assinados estão sendo preparados',
    unavailableText: 'Versões antigas não são oferecidas como a versão atual. Use o aplicativo web enquanto os pacotes assinados são validados.',
    otherText: 'Versões nativas assinadas exigem runners das respectivas plataformas e ainda não foram publicadas.',
  },
};

export type DownloadPageCopy = {
  metaTitle: string;
  metaDescription: string;
  back: string;
  eyebrow: string;
  title: string;
  lead: string;
  latest: string;
  released: string;
  openWeb: string;
  webTitle: string;
  webText: string;
  chooseBuild: string;
  archiveKicker: string;
  archiveTitle: string;
  archiveText: string;
  allVersions: string;
  current: string;
  files: string;
  requirements: string;
  androidRequirement: string;
  linuxRequirement: string;
  securityTitle: string;
  securityText: string;
  manifest: string;
  signature: string;
  comingSoonTitle: string;
  comingSoonText: string;
};

export const downloadPageLabels: Record<Locale, DownloadPageCopy> = {
  en: {
    metaTitle: 'Download Pretty Listener for Android and Linux',
    metaDescription: 'Download the latest signed Pretty Listener APK, DEB, or AppImage, check SHA-256 signatures, and choose a specific release version.',
    back: 'Back to Pretty Listener', eyebrow: 'Verified application downloads',
    title: 'Download Pretty Listener', lead: 'Choose the web app, Android APK, or Linux desktop build. Every published file is versioned and verified before it appears here.',
    latest: 'Latest release', released: 'Released', openWeb: 'Open web app',
    webTitle: 'Pretty Listener for the web', webText: 'Use the application in a modern browser without installing it.', chooseBuild: 'Choose a build',
    archiveKicker: 'Release archive', archiveTitle: 'Choose a specific version', archiveText: 'Published versions keep their versioned filenames, checksums, and signed release metadata, so you can return to the exact Android or Linux release you need.', allVersions: 'View all versions', current: 'Current', files: 'Release files',
    requirements: 'System requirements', androidRequirement: 'Android 7.0 or newer · universal APK', linuxRequirement: '64-bit Linux · DEB or portable AppImage',
    securityTitle: 'Verify before installing', securityText: 'Compare SHA-256 checksums and verify the signed desktop manifest with the published Ed25519 key.', manifest: 'Release manifest', signature: 'Desktop signature',
    comingSoonTitle: 'More platforms', comingSoonText: 'Signed Windows, macOS, and iOS builds are not published yet. Unavailable platforms are never shown as working downloads.',
  },
  ru: {
    metaTitle: 'Скачать Pretty Listener для Android и Linux',
    metaDescription: 'Скачайте последнюю подписанную версию Pretty Listener: APK для Android, DEB или AppImage для Linux. Доступны SHA-256 и выбор версии.',
    back: 'Вернуться к Pretty Listener', eyebrow: 'Проверенные сборки приложения',
    title: 'Скачать Pretty Listener', lead: 'Откройте веб-приложение или скачайте APK для Android и приложение для Linux. Каждый файл имеет версию и проходит проверку перед публикацией.',
    latest: 'Последний релиз', released: 'Опубликован', openWeb: 'Открыть веб-приложение',
    webTitle: 'Pretty Listener в браузере', webText: 'Работайте в современном браузере без установки.', chooseBuild: 'Выбрать сборку',
    archiveKicker: 'Архив релизов', archiveTitle: 'Выберите определенную версию', archiveText: 'Для опубликованных версий сохраняются имена файлов, контрольные суммы и подписанные данные релиза.', allVersions: 'Все версии', current: 'Текущая', files: 'Файлы релиза',
    requirements: 'Системные требования', androidRequirement: 'Android 7.0 и новее · универсальный APK', linuxRequirement: '64-битный Linux · DEB или переносимый AppImage',
    securityTitle: 'Проверьте файл перед установкой', securityText: 'Сравните SHA-256 и проверьте подписанный манифест приложения для компьютера опубликованным ключом Ed25519.', manifest: 'Манифест релиза', signature: 'Подпись приложения',
    comingSoonTitle: 'Другие платформы', comingSoonText: 'Подписанные сборки для Windows, macOS и iOS пока не опубликованы. Недоступные платформы не выдаются за рабочие загрузки.',
  },
  de: {
    metaTitle: 'Pretty Listener für Android und Linux herunterladen', metaDescription: 'Die neueste signierte Pretty Listener APK, DEB oder AppImage herunterladen, SHA-256 prüfen und eine bestimmte Version wählen.',
    back: 'Zurück zu Pretty Listener', eyebrow: 'Geprüfte App-Downloads', title: 'Pretty Listener herunterladen', lead: 'Web-App öffnen oder geprüfte Builds für Android und Linux herunterladen. Jede Datei ist versioniert und vor der Veröffentlichung geprüft.',
    latest: 'Neueste Version', released: 'Veröffentlicht', openWeb: 'Web-App öffnen', webTitle: 'Pretty Listener im Web', webText: 'Ohne Installation in einem modernen Browser verwenden.', chooseBuild: 'Build auswählen',
    archiveKicker: 'Versionsarchiv', archiveTitle: 'Bestimmte Version auswählen', archiveText: 'Veröffentlichte Versionen behalten Dateinamen, Prüfsummen und signierte Metadaten.', allVersions: 'Alle Versionen', current: 'Aktuell', files: 'Release-Dateien',
    requirements: 'Systemanforderungen', androidRequirement: 'Android 7.0 oder neuer · universelle APK', linuxRequirement: '64-Bit-Linux · DEB oder portable AppImage',
    securityTitle: 'Vor der Installation prüfen', securityText: 'SHA-256 vergleichen und das signierte Desktop-Manifest mit dem Ed25519-Schlüssel prüfen.', manifest: 'Release-Manifest', signature: 'Desktop-Signatur', comingSoonTitle: 'Weitere Plattformen', comingSoonText: 'Signierte Builds für Windows, macOS und iOS sind noch nicht veröffentlicht.',
  },
  fr: {
    metaTitle: 'Télécharger Pretty Listener pour Android et Linux', metaDescription: 'Téléchargez la dernière APK, DEB ou AppImage signée de Pretty Listener, vérifiez SHA-256 et choisissez une version précise.',
    back: 'Retour à Pretty Listener', eyebrow: 'Téléchargements vérifiés', title: 'Télécharger Pretty Listener', lead: 'Ouvrez l’application web ou téléchargez les versions vérifiées pour Android et Linux. Chaque fichier est versionné et contrôlé.',
    latest: 'Dernière version', released: 'Publiée', openWeb: 'Ouvrir l’application web', webTitle: 'Pretty Listener sur le web', webText: 'Utilisez l’application dans un navigateur moderne sans installation.', chooseBuild: 'Choisir une version',
    archiveKicker: 'Archive des versions', archiveTitle: 'Choisir une version précise', archiveText: 'Les versions publiées conservent leurs fichiers, sommes de contrôle et métadonnées signées.', allVersions: 'Toutes les versions', current: 'Actuelle', files: 'Fichiers de version',
    requirements: 'Configuration requise', androidRequirement: 'Android 7.0 ou plus récent · APK universelle', linuxRequirement: 'Linux 64 bits · DEB ou AppImage portable',
    securityTitle: 'Vérifier avant installation', securityText: 'Comparez SHA-256 et vérifiez le manifeste desktop signé avec la clé Ed25519 publiée.', manifest: 'Manifeste de version', signature: 'Signature desktop', comingSoonTitle: 'Autres plateformes', comingSoonText: 'Les versions signées Windows, macOS et iOS ne sont pas encore publiées.',
  },
  it: {
    metaTitle: 'Scarica Pretty Listener per Android e Linux', metaDescription: 'Scarica l’ultima APK, DEB o AppImage firmata di Pretty Listener, verifica SHA-256 e scegli una versione specifica.',
    back: 'Torna a Pretty Listener', eyebrow: 'Download verificati', title: 'Scarica Pretty Listener', lead: 'Apri l’app web o scarica build verificate per Android e Linux. Ogni file è versionato e controllato prima della pubblicazione.',
    latest: 'Ultima versione', released: 'Pubblicata', openWeb: 'Apri l’app web', webTitle: 'Pretty Listener sul web', webText: 'Usa l’applicazione in un browser moderno senza installazione.', chooseBuild: 'Scegli una build',
    archiveKicker: 'Archivio versioni', archiveTitle: 'Scegli una versione specifica', archiveText: 'Le versioni pubblicate conservano file, checksum e metadati firmati.', allVersions: 'Tutte le versioni', current: 'Corrente', files: 'File della versione',
    requirements: 'Requisiti di sistema', androidRequirement: 'Android 7.0 o successivo · APK universale', linuxRequirement: 'Linux 64 bit · DEB o AppImage portatile',
    securityTitle: 'Verifica prima di installare', securityText: 'Confronta SHA-256 e verifica il manifesto desktop firmato con la chiave Ed25519.', manifest: 'Manifesto versione', signature: 'Firma desktop', comingSoonTitle: 'Altre piattaforme', comingSoonText: 'Le build firmate per Windows, macOS e iOS non sono ancora pubblicate.',
  },
  es: {
    metaTitle: 'Descargar Pretty Listener para Android y Linux', metaDescription: 'Descarga la última APK, DEB o AppImage firmada de Pretty Listener, verifica SHA-256 y elige una versión concreta.',
    back: 'Volver a Pretty Listener', eyebrow: 'Descargas verificadas', title: 'Descargar Pretty Listener', lead: 'Abre la aplicación web o descarga versiones verificadas para Android y Linux. Cada archivo tiene versión y se comprueba antes de publicarse.',
    latest: 'Última versión', released: 'Publicada', openWeb: 'Abrir aplicación web', webTitle: 'Pretty Listener en la web', webText: 'Usa la aplicación en un navegador moderno sin instalarla.', chooseBuild: 'Elegir versión',
    archiveKicker: 'Archivo de versiones', archiveTitle: 'Elige una versión concreta', archiveText: 'Las versiones publicadas conservan archivos, sumas de control y metadatos firmados.', allVersions: 'Todas las versiones', current: 'Actual', files: 'Archivos de versión',
    requirements: 'Requisitos del sistema', androidRequirement: 'Android 7.0 o posterior · APK universal', linuxRequirement: 'Linux de 64 bits · DEB o AppImage portátil',
    securityTitle: 'Verifica antes de instalar', securityText: 'Compara SHA-256 y verifica el manifiesto de escritorio firmado con la clave Ed25519.', manifest: 'Manifiesto de versión', signature: 'Firma de escritorio', comingSoonTitle: 'Más plataformas', comingSoonText: 'Las versiones firmadas para Windows, macOS y iOS aún no están publicadas.',
  },
  pt: {
    metaTitle: 'Baixar Pretty Listener para Android e Linux', metaDescription: 'Baixe a APK, DEB ou AppImage assinada mais recente do Pretty Listener, confira SHA-256 e escolha uma versão específica.',
    back: 'Voltar ao Pretty Listener', eyebrow: 'Downloads verificados', title: 'Baixar Pretty Listener', lead: 'Abra o aplicativo web ou baixe versões verificadas para Android e Linux. Cada arquivo tem versão e é conferido antes da publicação.',
    latest: 'Versão mais recente', released: 'Publicada', openWeb: 'Abrir aplicativo web', webTitle: 'Pretty Listener na web', webText: 'Use o aplicativo num navegador moderno sem instalação.', chooseBuild: 'Escolher versão',
    archiveKicker: 'Arquivo de versões', archiveTitle: 'Escolha uma versão específica', archiveText: 'As versões publicadas mantêm arquivos, somas de verificação e metadados assinados.', allVersions: 'Todas as versões', current: 'Atual', files: 'Arquivos da versão',
    requirements: 'Requisitos do sistema', androidRequirement: 'Android 7.0 ou mais recente · APK universal', linuxRequirement: 'Linux 64 bits · DEB ou AppImage portátil',
    securityTitle: 'Confira antes de instalar', securityText: 'Compare SHA-256 e verifique o manifesto desktop assinado com a chave Ed25519.', manifest: 'Manifesto da versão', signature: 'Assinatura desktop', comingSoonTitle: 'Mais plataformas', comingSoonText: 'As versões assinadas para Windows, macOS e iOS ainda não foram publicadas.',
  },
};

export const demoLabels: Record<Locale, {
  synced: string;
  dialogs: string;
  today: string;
  interview: string;
  weekly: string;
  input: string;
  output: string;
  transcript: string;
  speakers: string;
  summary: string;
  processing: string;
  liveProgress: string;
  orderedConversation: string;
  searchAndSummary: string;
  ready: string;
  decision: string;
  action: string;
  question: string;
  version: string;
  utterances: string;
  export: string;
  mobileQuestion: string;
}> = {
  en: { synced: 'Synced', dialogs: 'Dialogs', today: 'Today', interview: 'Research interview', weekly: 'Weekly review', input: 'Input', output: 'Output', transcript: 'Transcript', speakers: 'Speakers', summary: 'Summary', processing: 'Processing 8 of 10', liveProgress: 'Live progress without blocking the transcript', orderedConversation: 'Speaker-aware, chronological conversation', searchAndSummary: 'Search and summary in the same dialog', ready: 'Ready', decision: 'Decision', action: 'Action item', question: 'Open question', version: 'Version 3', utterances: '12 utterances', export: 'Export', mobileQuestion: 'Which recording flow should be available first on mobile?' },
  ru: { synced: 'Синхронизировано', dialogs: 'Диалоги', today: 'Сегодня', interview: 'Исследовательское интервью', weekly: 'Еженедельный обзор', input: 'Вход', output: 'Выход', transcript: 'Расшифровка', speakers: 'Собеседники', summary: 'Итоги', processing: 'Обработка 8 из 10', liveProgress: 'Ход обработки не блокирует расшифровку', orderedConversation: 'Хронология с учетом собеседников', searchAndSummary: 'Поиск и итоги в одном диалоге', ready: 'Готово', decision: 'Решение', action: 'Задача', question: 'Открытый вопрос', version: 'Версия 3', utterances: '12 реплик', export: 'Экспорт', mobileQuestion: 'Какой сценарий записи первым выпустить на телефоне?' },
  de: { synced: 'Synchronisiert', dialogs: 'Dialoge', today: 'Heute', interview: 'Forschungsinterview', weekly: 'Wochenrückblick', input: 'Eingang', output: 'Ausgang', transcript: 'Transkript', speakers: 'Sprecher', summary: 'Zusammenfassung', processing: 'Verarbeitung 8 von 10', liveProgress: 'Live-Fortschritt ohne blockiertes Transkript', orderedConversation: 'Chronologisches Gespräch mit Sprechern', searchAndSummary: 'Suche und Zusammenfassung im selben Dialog', ready: 'Bereit', decision: 'Entscheidung', action: 'Aufgabe', question: 'Offene Frage', version: 'Version 3', utterances: '12 Beiträge', export: 'Export', mobileQuestion: 'Welcher Aufnahmeablauf soll zuerst mobil verfügbar sein?' },
  fr: { synced: 'Synchronisé', dialogs: 'Dialogues', today: 'Aujourd’hui', interview: 'Entretien de recherche', weekly: 'Revue hebdomadaire', input: 'Entrée', output: 'Sortie', transcript: 'Transcription', speakers: 'Intervenants', summary: 'Résumé', processing: 'Traitement 8 sur 10', liveProgress: 'Progression sans bloquer la transcription', orderedConversation: 'Conversation chronologique par intervenant', searchAndSummary: 'Recherche et résumé dans le même dialogue', ready: 'Prêt', decision: 'Décision', action: 'Action', question: 'Question ouverte', version: 'Version 3', utterances: '12 interventions', export: 'Exporter', mobileQuestion: 'Quel flux d’enregistrement proposer d’abord sur mobile ?' },
  it: { synced: 'Sincronizzato', dialogs: 'Dialoghi', today: 'Oggi', interview: 'Intervista di ricerca', weekly: 'Revisione settimanale', input: 'Ingresso', output: 'Uscita', transcript: 'Trascrizione', speakers: 'Parlanti', summary: 'Riepilogo', processing: 'Elaborazione 8 di 10', liveProgress: 'Avanzamento senza bloccare la trascrizione', orderedConversation: 'Conversazione cronologica per parlante', searchAndSummary: 'Ricerca e riepilogo nello stesso dialogo', ready: 'Pronto', decision: 'Decisione', action: 'Attività', question: 'Domanda aperta', version: 'Versione 3', utterances: '12 interventi', export: 'Esporta', mobileQuestion: 'Quale flusso di registrazione deve arrivare prima su mobile?' },
  es: { synced: 'Sincronizado', dialogs: 'Diálogos', today: 'Hoy', interview: 'Entrevista de investigación', weekly: 'Revisión semanal', input: 'Entrada', output: 'Salida', transcript: 'Transcripción', speakers: 'Hablantes', summary: 'Resumen', processing: 'Procesando 8 de 10', liveProgress: 'Progreso sin bloquear la transcripción', orderedConversation: 'Conversación cronológica por hablante', searchAndSummary: 'Búsqueda y resumen en el mismo diálogo', ready: 'Listo', decision: 'Decisión', action: 'Tarea', question: 'Pregunta abierta', version: 'Versión 3', utterances: '12 intervenciones', export: 'Exportar', mobileQuestion: '¿Qué flujo de grabación debe llegar primero al móvil?' },
  pt: { synced: 'Sincronizado', dialogs: 'Diálogos', today: 'Hoje', interview: 'Entrevista de pesquisa', weekly: 'Revisão semanal', input: 'Entrada', output: 'Saída', transcript: 'Transcrição', speakers: 'Falantes', summary: 'Resumo', processing: 'Processando 8 de 10', liveProgress: 'Progresso sem bloquear a transcrição', orderedConversation: 'Conversa cronológica por falante', searchAndSummary: 'Pesquisa e resumo no mesmo diálogo', ready: 'Pronto', decision: 'Decisão', action: 'Tarefa', question: 'Pergunta aberta', version: 'Versão 3', utterances: '12 falas', export: 'Exportar', mobileQuestion: 'Qual fluxo de gravação deve chegar primeiro ao mobile?' },
};
