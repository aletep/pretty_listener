# Техническое задание: Web и Mobile frontend Pretty Listener

Версия документа: 2.0

Статус: целевое ТЗ для оценки, проектирования, разработки и приемки

Целевые платформы: Web, PWA, Android, iOS

Язык документа: русский; исходный язык пользовательских текстов: English

## 1. Назначение документа

Документ описывает публичный сайт и пользовательские cloud-клиенты Pretty Listener. Он должен быть достаточен для:

- оценки состава и этапов работ;
- подготовки UX/UI-макетов;
- согласования контрактов с backend-командой;
- реализации web и mobile клиентов;
- составления тест-плана и приемки релиза.

Требования с пометкой P0 обязательны для MVP. P1 входят в первый стабильный релиз после MVP, если не блокируют P0. P2 являются развитием продукта и не должны усложнять архитектуру MVP.

Термины:

- landing - публичная индексируемая часть сайта;
- app - интерфейс после авторизации;
- web app - Flutter Web приложение на маршруте `/app`;
- mobile app - тот же Flutter-код, собранный для Android/iOS;
- desktop - существующее PySide desktop-приложение;
- backend - существующий FastAPI/Keycloak/cloud processing контур;
- dialog - отдельная встреча, разговор или импортированная запись;
- utterance - одна распознанная реплика;
- self - речь пользователя с микрофона;
- remote - речь собеседника или речь из импортированного/разрешенного системного audio.

## 2. Проверенные источники требований

ТЗ сверено с текущими файлами проекта:

- `../desktop/README.md` - фактические сценарии desktop, ограничения audio, импорт, summaries и export;
- `../desktop/ui.py` - dialogs sidebar, transport controls, meters, chat, speakers, export, summary и settings;
- `../desktop/settings.py` - темы, языки и параметры export;
- `../desktop/i18n.py` и `../desktop/i18n_catalogs.py` - поддерживаемые языки;
- `../backend/BACKEND_TECHNICAL_SPEC.md` - целевая cloud-архитектура;
- `../backend/pretty_listener_backend/api/` - уже реализованные REST/WebSocket endpoints;
- `../infra/keycloak/pretty-listener-realm.json` - текущие OIDC clients;
- `../desktop/packaging/assets/` - логотип и application icons.

В API-разделах документа явно различаются:

- **Current** - endpoint уже присутствует в backend-коде;
- **Required** - endpoint или поле необходимо добавить до выпуска соответствующего frontend-сценария.

Frontend не должен молча подменять отсутствующий backend-контракт локальной бизнес-логикой.

## 3. Архитектурное решение

### 3.1 Принятое решение

Продуктовый интерфейс реализуется на Flutter + Dart единым кодовым базисом для:

- Flutter Web;
- PWA shell;
- Android;
- iOS.

Публичный landing реализуется как отдельная statically generated часть внутри `frontend/landing` и не загружает Flutter engine. Базовый вариант - Astro в режиме static output с минимальным client JavaScript. Flutter Web размещается на `/app` и собирается из `frontend/app`.

Целевая структура:

```text
frontend/
  landing/              # Astro SSG: public pages, SEO, legal pages
  app/                  # Flutter: Web, PWA, Android, iOS
  design/               # shared tokens, logo derivatives, content assets
  FRONTEND_TECHNICAL_SPEC.md
```

Отдельный React web app и отдельный Flutter mobile app не создаются. Такой split потребовал бы дважды реализовать dialogs, recorder, chat, speakers, summaries, export, sync и все состояния ошибок. Static landing является узким исключением ради быстрой загрузки, SEO, доступного HTML и корректных social previews; продуктовая логика в нем отсутствует.

Отдельное ТЗ в `mobile/` на этом этапе не требуется: mobile является platform target общего Flutter-приложения. В `mobile/` позднее могут находиться только store metadata, mobile-only native bridges и release automation.

### 3.2 Размещение

- `/` - English landing и точка определения языка;
- `/en/`, `/ru/`, `/de/`, `/fr/`, `/it/`, `/es/`, `/pt/` - индексируемые локализованные landing pages;
- `/app/login` и `/app/auth/callback` - Flutter Web auth entry/callback;
- `/app/*` - Flutter Web;
- `/legal/*` или локализованные эквиваленты - public legal pages;
- один домен предпочтительнее нескольких, чтобы не усложнять CORS, cookies, redirects и аналитику.

Web server/CDN обязан поддерживать history fallback только для `/app/*`. Landing routes должны отдавать самостоятельный HTML и не попадать в Flutter fallback.

Flutter Web собирается с base href `/app/`; asset URLs остаются работоспособными на nested routes. `/app/auth/callback` и app shell отдаются с `Cache-Control: no-store` для HTML, тогда как hashed static assets могут кэшироваться immutable. Landing CTA сначала открывает `/app/login`, поэтому PKCE transaction создается Flutter auth adapter, а не дублируется в Astro.

### 3.3 Shared design contract

Landing и Flutter app используют одни продуктовые основы:

- логотип и app icons;
- названия цветов и semantic states;
- типографическую шкалу;
- spacing, radii и breakpoints;
- тексты названий функций;
- правила Light/Dark themes.

Source of truth для tokens размещается в `frontend/design`. Build-step генерирует CSS variables для landing и Dart constants/ThemeExtension для Flutter. Ручное ведение двух расходящихся палитр не допускается.

## 4. Продукт и аудитория

### 4.1 Короткое описание

Pretty Listener помогает записывать разрешенные пользователем разговоры, превращать речь в читаемый transcript, различать участников, искать по сказанному, готовить structured summary и экспортировать результат. Web/mobile захватывают или принимают audio, а распознавание и summaries выполняет backend.

### 4.2 Основные аудитории

- специалисты и небольшие команды, которым нужно фиксировать встречи и договоренности;
- интервьюеры и исследователи, работающие с длинными разговорами;
- студенты и преподаватели, сохраняющие лекции с разрешения участников;
- пользователи desktop-версии, которым нужен доступ к тем же диалогам с телефона и браузера;
- люди, которым нужен бесплатный и понятный инструмент без ручного переписывания записи.

### 4.3 Jobs to be done

1. Перед встречей пользователь быстро открывает приложение, создает dialog и начинает запись без настройки моделей.
2. Во время разговора пользователь видит, что microphone работает, chunks отправляются, а реплики появляются в правильном порядке.
3. После разговора пользователь находит конкретную фразу, переименовывает speakers, читает summary и скачивает результат.
4. Пользователь загружает существующий audio/video файл и получает dialog без локального transcoding на устройстве.
5. Пользователь начинает работу в web, а затем открывает тот же dialog на mobile или desktop.
6. При нестабильной сети пользователь не теряет уже записанные chunks и понимает, что сохранено локально, что загружено и что обработано.

### 4.4 Продуктовые принципы

- Пользователь всегда понимает, идет ли запись и отправляется ли audio в cloud.
- Cloud processing не маскируется формулировками о полностью локальной обработке.
- Сложность STT/LLM providers скрыта за backend; в клиенте нет API keys и выбора инфраструктурных routes.
- Визуально продукт остается рабочим инструментом: компактным, спокойным и пригодным для длинных dialogs.
- Сильные маркетинговые формулировки опираются только на реально доступные функции. Запрещены выдуманные отзывы, customer logos, оценки точности, число пользователей и неподтвержденные privacy claims.

## 5. Цели и измеримые результаты

### 5.1 P0 цели

1. Публично и понятно объяснить пользу продукта до авторизации.
2. Довести пользователя от landing до Google/Yandex login и первого dialog.
3. Обеспечить functional parity с основными desktop-сценариями через cloud backend.
4. Дать один account и согласованные данные в web/mobile/desktop.
5. Автоматически применить системные theme и locale, сохранив ручной выбор.
6. Не потерять принятые к записи chunks при reconnect, restart приложения или out-of-order backend processing.

### 5.2 Product metrics

Метрики используются для проверки воронки, но не должны содержать transcript/audio/token data:

- landing primary CTA click-through;
- auth start -> auth success conversion;
- auth success -> first dialog created;
- first dialog -> first successful transcript;
- доля failed/abandoned transcription sessions;
- время от Stop до terminal session state;
- WebSocket reconnect success;
- crash-free sessions на mobile.

Числовые business targets задаются владельцем продукта после появления baseline. Технические performance targets приведены ниже.

## 6. Объем релизов

### 6.1 P0: MVP

- localized selling landing;
- Light/Dark/System theme behavior;
- Google/Yandex authorization через Keycloak/OIDC;
- authenticated shell и onboarding;
- dialogs create/list/open/rename/delete;
- microphone recording на web/mobile;
- backend chunk upload, progress и ordered transcript;
- media file import через backend;
- chat, search, speakers, summary versions, export;
- account, devices, language, theme, permissions и privacy settings;
- local cache, outbox, reconnect и понятный offline state;
- responsive web и native Android/iOS builds.

### 6.2 P1: первый стабильный релиз

- installable PWA с offline app shell;
- optional browser tab/screen audio там, где browser действительно его предоставляет;
- folder/multi-file import;
- resumable large upload;
- account deletion и data export;
- in-app notification о готовом long-running import/summary;
- tablet-specific layout и landscape recording screen.

### 6.3 P2: развитие

- background mobile recording после отдельной legal/platform проработки;
- mobile push notifications;
- public sharing/collaboration;
- subscriptions/payments;
- advanced transcript editing;
- organization/team workspaces.

### 6.4 Не входит

- local Whisper, Silero, GGUF или Ollama внутри Flutter;
- ввод provider API keys пользователем;
- гарантированный захват audio других приложений на всех web/mobile платформах;
- скрытая запись или запуск microphone без явного действия;
- автоматическая публикация transcript;
- admin panel backend providers/routes.

### 6.5 Матрица соответствия desktop

| Desktop capability | Web/Mobile target | Комментарий |
|---|---|---|
| Microphone input | P0 parity | захват client, processing backend |
| System/output audio | Web P1 partial; Mobile вне P0 | только browser tab/screen capability; полного parity нет |
| Blue input/red output meters | P0 input; conditional output | meter показывается только для реально захваченного source |
| Audio device hot-plug | P0 graceful recovery | platform adapter отслеживает route/device changes |
| Local Silero/WebRTC VAD | не переносится как ML engine | backend обрабатывает speech; client может использовать простой silence boundary |
| Local faster-whisper | заменено | cloud transcription backend |
| Dialogs CRUD/sidebar | P0 parity | адаптивный sidebar/list |
| Media file import | P0 | original file -> backend transcode/STT |
| Folder import | P1 | зависит от platform picker/backend batch API |
| Chat self/remote | P0 parity | virtualized, realtime, offline cache |
| Search with next/previous | P0 parity | backend search + local loaded search |
| Speaker rename/merge/remove | P0 parity | cloud aggregates и consent-aware voiceprints |
| Voiceprints | P0 conditional | только после отдельного consent; vectors не выводятся UI |
| Export 6 formats/options | P0 parity | backend export job, web download/mobile share |
| Summary versions | P0 parity | backend summary job вместо local GGUF/Ollama |
| Local model/provider settings | не переносится | routing/models/API keys принадлежат backend/admin |
| System + desktop themes | адаптировано | System/Light/Dark по исходному требованию, без отдельных Blue/Black modes |
| 7 interface languages | P0 parity | English fallback вместо historical Russian empty-locale behavior |
| Fully local/offline processing | не переносится | cache/queue offline-tolerant, processing требует backend |

Любое отличие, особенно system audio и fully local processing, должно быть отражено в landing/FAQ и onboarding без обещания полного desktop parity на технически ограниченной платформе.

## 7. Поддерживаемые платформы

### 7.1 Web

P0 browser matrix:

- последние две стабильные major versions Chrome и Edge;
- последние две стабильные major versions Firefox;
- последние две стабильные major versions Safari на macOS/iOS;
- ширина viewport от 320 px;
- keyboard, mouse, touch и trackpad input.

Функции с неодинаковой browser support реализуются через capability detection, а не user-agent checks. Microphone recording является P0. Screen/tab audio является progressive enhancement и может быть скрыт.

Публичный landing должен оставаться читаемым и содержать рабочие ссылки при отключенном JavaScript. Flutter app требует JavaScript и показывает отдельную локализованную страницу, если он отключен.

### 7.2 Mobile

Минимальная продуктовая матрица:

- Android 9 / API 28 и выше;
- iOS 15 и выше;
- phones portrait/landscape;
- tablets portrait/landscape.

Минимальные версии должны быть подтверждены до создания store listings и зафиксированы в Flutter/native build settings. Повышение требований после публикации считается breaking product decision.

### 7.3 PWA

PWA является web-вариантом, а не заменой native mobile release. Она должна иметь:

- manifest с product name, short name, icons и theme colors;
- installable shell там, где browser поддерживает установку;
- корректный update prompt без бесконечной перезагрузки;
- offline fallback для app shell и cached dialogs;
- отсутствие cache-first поведения для auth callback, API и presigned upload URLs.

## 8. Localization

### 8.1 Языки

Frontend обязан поддерживать все языки desktop:

| Language | Code |
|---|---|
| English | `en` |
| Russian | `ru` |
| German | `de` |
| French | `fr` |
| Italian | `it` |
| Spanish | `es` |
| Portuguese | `pt` |

English является source locale и fallback. Неподдерживаемая, пустая или ошибочная locale всегда разрешается в `en`, даже если desktop для некоторых системных значений исторически выбирает Russian.

### 8.2 Приоритет выбора

После авторизации:

1. явный account preference;
2. локальный явный preference для текущей установки;
3. locale ОС/browser;
4. English.

До авторизации:

1. выбранный пользователем язык landing;
2. `Accept-Language`/browser locale;
3. English.

Режим System хранится отдельно от вычисленного языка. Если пользователь выбрал System и сменил язык ОС, интерфейс должен применить новый поддерживаемый язык при следующем запуске. Рекомендуемый cloud contract: `cloud_settings.locale_mode = system|explicit`, а поле `locale` содержит последнее вычисленное значение.

### 8.3 Landing URLs и SEO

- каждый язык имеет постоянный URL;
- у страниц есть self-canonical и полный набор `hreflang`, включая `x-default`;
- `/` содержит English HTML и может выполнить одноразовый locale redirect для реального пользователя;
- ручной выбор записывается в first-party storage и отменяет auto redirect;
- смена языка сохраняет текущий semantic route/anchor, если эквивалент существует.

### 8.4 Правила перевода

- Flutter strings хранятся в ARB; landing messages - в typed locale dictionaries;
- catalog parity проверяется в CI для всех семи языков;
- запрещены concatenated phrases, зависящие от порядка слов;
- plurals, dates, time, numbers и file sizes форматируются locale-aware библиотеками;
- transcript не переводится автоматически;
- summary language задается пользователем или определяется backend, но всегда явно показывается;
- product name Pretty Listener не переводится;
- кнопки должны сохранять смысл, а не буквальную длину English текста;
- проверяются German/French как потенциально длинные строки и mobile text scale 200%.

## 9. Темы и visual system

### 9.1 Theme modes

Пользователь выбирает System, Light или Dark. Доступны две визуальные схемы: Light и Dark.

Приоритет после авторизации:

1. account preference;
2. local preference;
3. системный `prefers-color-scheme`/platform brightness.

Landing применяет CSS media query до первого paint. Flash неверной темы не допускается. Flutter app устанавливает theme до отображения authenticated shell.

### 9.2 Направление дизайна

Интерфейс должен ощущаться как спокойный инструмент для повторной ежедневной работы, а landing - как его более выразительное, но честное продолжение.

- Основные brand accents берутся из логотипа: cyan/blue для listening/input и coral/red для recording/output/primary attention.
- Neutral surfaces остаются светло-серыми/белыми в Light и почти черными/графитовыми в Dark.
- Success использует зеленый, warning - amber, errors - red; состояние нельзя передавать только цветом.
- Не использовать декоративные gradient orbs, bokeh, glassmorphism и однотонную purple/blue тему.
- Cards имеют radius не более 8 px; sections landing не оформляются как вложенные cards.
- Для знакомых действий используются icons; текст остается у primary commands, где смысл без подписи неоднозначен.
- Одна icon family используется в landing и app; предпочтительны Lucide-compatible icons.
- Desktop UI является функциональным ориентиром, но не pixel-perfect шаблоном. Flutter должен улучшить hierarchy, narrow layouts, empty/error states и touch ergonomics.

### 9.3 Базовые semantic tokens

Начальная палитра согласуется с существующим desktop theme и уточняется дизайнером только после contrast check:

| Token | Light | Dark | Назначение |
|---|---|---|---|
| background | `#F6F7F9` | `#090909` | page/app background |
| surface | `#FFFFFF` | `#121212` | panels, dialogs |
| text | `#17202A` | `#F1F1F1` | primary text |
| text-muted | `#657080` | `#AAAAAA` | metadata |
| border | `#D7DCE3` | `#363636` | dividers/controls |
| input | `#2F7DE1` | `#3B82F6` | microphone/self activity |
| record | `#DF4B4B` | `#EF5350` | active recording/danger |
| accent | `#5B6FDD` | `#7C8CFF` | links/selection |
| self-bubble | `#DCF1E5` | `#123524` | self utterance |
| remote-bubble | `#EEF2F6` | `#1C1C1C` | remote utterance |

Final tokens должны пройти WCAG AA. Brand cyan/coral можно использовать активнее на landing artwork, но большие text surfaces не должны становиться малоконтрастными.

### 9.4 Assets

- logo source: `../desktop/packaging/assets/pretty-listener-1024.png`;
- подготовить transparent/optimized derivatives, если текущий PNG содержит нежелательный фон;
- favicon: 16/32/48 px плюс SVG или modern PNG, если будет подготовлен source;
- PWA icons: 192/512 px, обычный и maskable;
- iOS/Android icons генерируются из согласованного master без мелкого текста;
- social preview: 1200x630, product name + настоящий UI, отдельные Light/Dark варианты необязательны;
- screenshots landing и stores создаются из реального staging app с demo data без персональных данных.

## 10. Information architecture

### 10.1 Public routes

- `/` и `/{locale}/` - landing;
- `/{locale}/privacy` - privacy policy;
- `/{locale}/terms` - terms;
- `/{locale}/voiceprint-consent` - voiceprint policy/consent explanation;
- `/{locale}/download` - desktop/mobile downloads, только когда artifacts опубликованы;

### 10.2 Authenticated web routes

- `/app/login` - provider chooser/auth start, доступен без session;
- `/app/auth/callback` - OIDC callback, доступен без session, no-index и no-store;
- `/app` - redirect на dialogs или последний доступный dialog;
- `/app/dialogs` - dialogs list/empty state;
- `/app/dialogs/:dialogId/transcript` - dialog transcript;
- `/app/dialogs/:dialogId/speakers` - speakers в контексте dialog;
- `/app/dialogs/:dialogId/summary` - summaries;
- `/app/dialogs/:dialogId/export` - export;
- `/app/record` - запись/создание dialog на narrow layout;
- `/app/import` - media import;
- `/app/settings/profile`;
- `/app/settings/devices`;
- `/app/settings/audio`;
- `/app/settings/privacy`;
- `/app/offline` - recovery details, если требуется отдельный route.

Login/callback routes исключены из auth guard. Для остальных routes guard сохраняет intended destination и возвращает пользователя туда после login. Несуществующий или недоступный dialog показывает localized 404/permission state, а не пустой экран.

### 10.3 Web layout

Breakpoints являются design tokens, начальные значения:

- compact: 320-599 px;
- medium: 600-1023 px;
- expanded: 1024 px и выше.

Expanded layout:

- compact top app bar;
- resizable dialogs sidebar 260-360 px;
- main dialog workspace;
- recorder/status strip остается видимым при переключении Transcript/Speakers/Summary/Export;
- sidebar можно свернуть; ширина хранится только локально.

Compact layout:

- dialogs и dialog workspace являются отдельными screens;
- tabs становятся horizontal tab strip/segmented navigation;
- recorder открывается как полноценный screen или persistent bottom sheet;
- export находится в dialog actions, а не занимает bottom navigation;
- browser Back возвращает к dialogs, а не покидает app неожиданно.

### 10.4 Mobile navigation

Нельзя переносить шесть desktop tabs в bottom navigation. Целевая структура:

- root navigation: Dialogs и Settings;
- primary Record action доступен из dialogs и выбранного dialog;
- внутри dialog: Transcript, Speakers, Summary;
- Import и Export доступны из явных actions/menu;
- на tablet используется navigation rail и split view;
- активная запись остается доступна из любого screen через компактный persistent indicator.

## 11. Публичный продающий landing

### 11.1 Задача landing

Landing должен за 5-10 секунд ответить на вопросы:

1. Что это: запись, transcription, organization и summaries разговоров.
2. Зачем мне это: меньше ручных заметок, проще найти договоренности и вернуться к сказанному.
3. Где работает: browser, mobile и desktop под одной учетной записью.
4. Сколько стоит: базовый cloud product бесплатен на условиях текущего free entitlement.
5. Что происходит с данными: processing выполняется backend, raw audio временное, voiceprints требуют отдельного consent.
6. Что нажать: использовать бесплатно через Google или Yandex.

Primary conversion: клик «Try for free» -> успешная авторизация -> первый dialog.

Secondary conversion: download desktop/mobile, только если соответствующий release реально доступен.

### 11.2 Positioning и tone of voice

Основное обещание: Pretty Listener превращает разговор в понятный, доступный для поиска результат: transcript, speakers, summary и export.

Tone:

- ясный, уверенный, без корпоративных клише;
- дружелюбный, но не игрушечный;
- privacy формулируется конкретно;
- не использовать «революционный AI», «100% точность», «полностью приватно» и подобные неподтвержденные обещания;
- бесплатность - преимущество, но не единственное содержание страницы.

### 11.3 Первый экран

Первый viewport обязан показать brand, пользу, CTA и реальный продукт.

Состав:

- compact header: logo + Pretty Listener, Product, Privacy, Download при наличии, language, theme, Sign in;
- H1: `Pretty Listener`;
- value line RU: «Разговоры превращаются в понятный текст и итоги.»;
- value line EN: «Turn conversations into clear transcripts and useful summaries.»;
- supporting copy RU: «Записывайте встречи, находите точные формулировки, различайте собеседников и получайте структурированные итоги на любом устройстве.»;
- supporting copy EN: «Record meetings, find the exact words, organize speakers, and get a structured summary on any device.»;
- primary CTA RU/EN: «Использовать бесплатно» / «Try for free»;
- CTA reassurance RU/EN: «Без оплаты и банковской карты» / «No payment or card required»;
- secondary CTA: «Посмотреть, как это работает» / «See how it works»;
- optional download CTA показывается только при опубликованном signed release;
- visual: настоящий screenshot/short muted demo Flutter app с dialog transcript, recording state и summary. Stock photography и абстрактная AI-иллюстрация не используются.

Hero строится как full-width composition, в которой product UI является главным visual proof. Hero text не помещается в card и не делится на банальный layout «текст слева, карточка справа». В нижней части каждого распространенного viewport должен быть виден следующий section cue.

### 11.4 Последовательность sections

1. **Hero / product promise.** Brand, value, CTA, настоящий интерфейс.
2. **Outcome strip.** Три коротких результата: «Transcript», «Speakers», «Summary & export»; это не неподтвержденные metrics.
3. **How it works.** Record or upload -> backend processes -> review, search and export.
4. **Product proof.** Крупный screenshot transcript с точечными callouts: self/remote, search, progress, speaker labels.
5. **Benefits.** Не пропустить договоренности; быстро найти цитату; получить structured follow-up; открыть dialog на другом устройстве.
6. **Use cases.** Meetings, interviews, lectures/notes. Каждый сценарий содержит concrete outcome, а не общий слоган.
7. **Cross-platform.** Web, Android, iOS, desktop; одна account и synchronized dialogs. Недоступные store links помечать Coming soon или скрывать.
8. **Privacy by clarity.** Что отправляется, зачем, как долго хранится raw audio, чем являются voiceprints и как отозвать consent.
9. **Free product statement.** Что именно доступно бесплатно и какие quotas действуют. Не писать Unlimited, если backend применяет quota.
10. **FAQ.** Не менее шести вопросов: стоимость, browser audio, mobile/desktop sync, supported languages, raw audio retention, consent/legal recording.
11. **Final CTA.** Повтор promise + Try for free.
12. **Footer.** Product, downloads, privacy, terms, language, version/company/contact information при наличии.

#### 11.4.1 Базовая content matrix

English является source copy, Russian - обязательная редакторская версия. Остальные пять переводов создаются после фиксации смысла.

| Блок | Russian baseline | English baseline |
|---|---|---|
| Hero value | Разговоры превращаются в понятный текст и итоги. | Turn conversations into clear transcripts and useful summaries. |
| Record/import | Запишите разговор или загрузите готовый файл. | Record a conversation or upload an existing file. |
| Processing | Pretty Listener распознает речь и собирает реплики в правильном порядке. | Pretty Listener transcribes speech and keeps every turn in order. |
| Find | Найдите точную формулировку, не переслушивая запись целиком. | Find the exact words without replaying the whole recording. |
| Speakers | Дайте собеседникам понятные имена и объедините дубликаты. | Name speakers clearly and merge duplicates. |
| Summary | Получите решения, задачи, вопросы и риски в структурированном виде. | Turn the conversation into decisions, action items, questions, and risks. |
| Continue anywhere | Откройте тот же диалог в браузере, на телефоне или desktop. | Continue with the same dialog on web, mobile, or desktop. |
| Free | Начните бесплатно, без оплаты и банковской карты. Действующие лимиты всегда видны в приложении. | Start free, with no payment or card required. Current limits are always visible in the app. |

FAQ должен давать короткие factual answers:

- **Pretty Listener бесплатен?** Да, первая версия использует free entitlement; не обещать unlimited и показывать действующие quotas.
- **Что можно записать в browser?** Microphone всегда; tab/screen audio только в поддерживаемых browsers после явного screen-share permission.
- **Хранится ли raw audio?** Только временно для processing/retry согласно опубликованной retention policy; точный срок берется из утвержденной policy.
- **Где выполняется распознавание?** В web/mobile версии - на backend. Desktop local mode описывается отдельно и не смешивается с cloud claims.
- **Синхронизируются ли устройства?** Да, после login dialogs доступны через общий account; pending/offline changes появляются после sync.
- **Какие языки интерфейса доступны?** English, Russian, German, French, Italian, Spanish и Portuguese. Это не обещание одинакового STT quality для всех языков.
- **Нужно ли предупреждать участников?** Пользователь обязан соблюдать применимые правила записи и информировать участников там, где это требуется.

### 11.5 Visual direction landing

- Основной фон нейтральный, accents cyan + coral повторяют logo и input/output roles.
- Не доминировать одним оттенком; transcript content, green self bubble и status colors добавляют функциональную палитру.
- Реальный UI должен быть достаточно крупным для чтения, без сильного blur, dark overlay или декоративного crop.
- Motion ограничивается короткой демонстрацией: meter reacts, utterance appears, summary state completes. Уважать `prefers-reduced-motion`.
- Hover/scroll effects не должны задерживать чтение или CTA.
- Sections являются full-width bands или unframed layouts; cards используются только для повторяемых use cases/FAQ controls.
- Mobile hero не превращается в уменьшенную desktop композицию: copy, CTA и ключевой fragment UI идут вертикально и помещаются без horizontal scroll.

### 11.6 CTA behavior

- Primary CTA открывает `/app/login` с безопасными locale/source parameters; Flutter auth adapter сохраняет locale, theme и return URL и запускает OIDC flow после выбора Google/Yandex.
- Sign in и Try for free ведут в один auth flow, но имеют разные analytics source values.
- Если Keycloak недоступен, показать inline error/retry и status link; не оставлять endless spinner.
- После login новый пользователь попадает в short onboarding/first dialog, существующий - в последний открытый или самый свежий dialog.
- Secondary anchor smooth-scroll допускается только при включенном JS; обычная anchor navigation остается рабочей.

### 11.7 Trust и достоверность

Разрешено показывать только проверяемые утверждения. До legal review privacy block использует factual wording из backend policy. Если production retention равен 24 часам, формулировка может быть: «Raw audio is used for processing and automatically removed within 24 hours». Значение не hardcode в нескольких местах: content source должен обновляться вместе с policy/config.

Landing обязан явно сообщать:

- cloud processing требует account и network;
- запись возможна только после permission/user action;
- пользователь отвечает за законность записи и информирование участников;
- voiceprint feature включается отдельным consent;
- transcript и summaries могут содержать ошибки и требуют проверки для важных решений.

### 11.8 SEO

Каждая locale page должна иметь:

- уникальные localized `title` и `description`;
- semantic H1-H3 hierarchy;
- canonical и `hreflang`;
- Open Graph и Twitter metadata;
- 1200x630 social image;
- JSON-LD `SoftwareApplication` с ценой 0 только если free availability подтверждена;
- sitemap.xml и robots.txt;
- indexable HTML content без ожидания hydration;
- noindex для auth callback, app routes и environment кроме production.

Title template EN: `Pretty Listener - Transcribe and summarize conversations`

Description EN: `Record or upload a conversation, get a searchable transcript, organize speakers, create a summary, and continue on web, mobile, or desktop.`

Title template RU: `Pretty Listener - запись, расшифровка и итоги разговоров`

Description RU: `Запишите разговор или загрузите файл, получите доступную для поиска расшифровку, назовите собеседников, подготовьте итоги и продолжите работу на любом устройстве.`

Exact localized metadata проходит редакторскую проверку; машинный перевод без review не является готовым результатом.

### 11.9 Landing performance budget

На production mobile profile:

- Lighthouse Performance >= 90;
- Accessibility >= 95;
- Best Practices >= 95;
- SEO >= 95;
- LCP <= 2.5 s at p75;
- CLS <= 0.1;
- INP <= 200 ms at p75;
- critical HTML/CSS/JS без hero media <= 200 KiB compressed;
- initial optimized hero image/video poster <= 300 KiB;
- Flutter bundle не загружается на landing до перехода в `/app`;
- fonts self-hosted или system-first, без render-blocking third-party requests;
- images имеют width/height, responsive sources, WebP/AVIF и lazy loading ниже fold.

Lighthouse budgets проверяются в CI на согласованном throttling profile. P75 Web Vitals подтверждаются production RUM после появления достаточного объема обезличенных samples; до этого используются lab measurements с теми же thresholds.

### 11.10 Landing analytics

Разрешенные events:

- `landing_view` с locale/theme/referrer category;
- `landing_cta_click` с placement;
- `auth_start` с provider;
- `auth_success` после callback;
- `download_click` с platform;
- `faq_open` с stable question id.

Запрещено отправлять transcript text, dialog titles, filenames, emails, token values, precise audio metadata и presigned URLs. Analytics включается с учетом применимого consent law и должна полностью отключаться configuration flag.

### 11.11 Acceptance landing

Landing принят, когда:

- без login понятны назначение, бесплатность, платформы и cloud processing;
- Light/Dark выбирается до paint по OS и переключается вручную;
- все семь locale доступны по прямым URL и default fallback равен English;
- primary CTA работает из hero и final section;
- нет ложных testimonials/metrics/claims;
- настоящий product screenshot читаем на desktop и mobile;
- page работает без JavaScript как информационная страница;
- metadata, sitemap, social preview и performance budgets проходят automated check;
- 320 px layout не имеет overflow, overlap и обрезанного CTA.

## 12. Authentication и account session

### 12.1 Identity model

OIDC authority: Keycloak realm `pretty-listener`.

Required identity providers: Google и Yandex.

API audience: `pretty-listener-api`.

Frontend не получает Google/Yandex passwords и не интегрирует собственную password form. Кнопки providers инициируют Authorization Code Flow with PKCE через Keycloak. Допускается передача identity-provider hint, чтобы пользователь сразу попал к выбранному provider.

Current:

- public client `pretty-listener-web` существует;
- redirect URIs настроены только для текущих local/dev web адресов;
- Google/Yandex identity providers в realm export не настроены;
- public client `pretty-listener-mobile` отсутствует.

Required до release:

- Google и Yandex IdP configuration для каждого environment;
- `pretty-listener-mobile` с PKCE S256;
- точные production redirect URIs и web origins;
- provider account linking policy и localized Keycloak theme;
- privacy/terms links на Keycloak login screen.

### 12.2 Web flow

1. Пользователь нажимает provider CTA.
2. Клиент создает `state`, `nonce`, PKCE verifier/challenge и сохраняет краткоживущий transaction state.
3. Browser переходит на Keycloak authorization endpoint.
4. Keycloak выполняет Google/Yandex login.
5. `/app/auth/callback` проверяет `state`, обменивает code, очищает URL и transaction data.
6. Клиент получает `/v1/me`, регистрирует device и запускает bootstrap.
7. Пользователь возвращается на сохраненный safe internal route.

Любой внешний return URL отвергается. Callback route не должен попадать в cache/history с authorization code.

Web transaction state хранится только в `sessionStorage` с коротким TTL и удаляется после success/error; он не содержит tokens. `/app/login` показывает две явные branded кнопки Google и Yandex по правилам их brand guidelines, а также ссылки Privacy/Terms. Generic email/password registration в P0 не показывается.

### 12.3 Mobile flow

- system browser, не embedded WebView;
- Authorization Code + PKCE S256;
- redirect `pretty-listener://auth/callback` для development;
- production использует claimed HTTPS App Links/Universal Links, если инфраструктура готова;
- app корректно восстанавливает flow после process recreation;
- отмена system browser возвращает localized canceled state, а не generic crash.

### 12.4 Token storage и refresh

Web:

- access/refresh tokens не сохраняются в `localStorage`;
- tokens находятся in-memory;
- после reload session восстанавливается через существующую Keycloak SSO session и новый authorization flow;
- при невозможности silent/session restore допускается короткий top-level redirect;
- CSP и dependency audit обязательны из-за XSS risk.

Mobile:

- refresh/access token material хранится только в Keychain/Android Keystore-backed secure storage;
- tokens не попадают в plain preferences, backup, clipboard или logs;
- device lock/biometric gate является P1 и не заменяет token encryption.

Общее:

- refresh выполняется до expiry с single-flight lock;
- API requests, получившие 401 из-за expiry, ждут один refresh и повторяются не более одного раза;
- `invalid_grant`, revoked device или terminated Keycloak session переводят app в signed-out state;
- logout завершает Keycloak session, очищает tokens, WebSocket, upload URLs и account-scoped state;
- при revoke текущего device пользователь предупреждается и выполняется logout.

### 12.5 Auth UI states

- idle;
- redirecting;
- callback processing;
- first profile/bootstrap loading;
- provider canceled;
- network unavailable;
- provider/Keycloak unavailable;
- account linking conflict;
- session expired;
- access denied/disabled account.

Для каждого error state нужны короткое объяснение, Retry, выбор другого provider, request/support id при наличии. Raw OIDC error description пользователю не показывается без безопасного mapping.

## 13. First-run onboarding

Onboarding показывается только после первого успешного login или при существенном изменении consent/policy. Не более трех коротких шагов:

1. **Welcome.** Что пользователь может сделать и что данные синхронизируются с account.
2. **Cloud processing.** Audio отправляется backend; ссылка на privacy/retention; acknowledgement не подменяет legal consent.
3. **Start.** Create first dialog или Import media.

Microphone permission запрашивается just in time после нажатия Start recording, а не сразу после login. Voiceprint consent запрашивается только перед первой функцией speaker recognition/voiceprint upload. Пользователь может закончить onboarding без выдачи microphone permission.

Returning user не видит onboarding и попадает в последний открытый доступный dialog. Если local account отличается от предыдущего, старый account cache не показывается даже на один frame.

## 14. Общий application shell

### 14.1 Global elements

- product logo/name с переходом к dialogs;
- текущий network/sync state;
- active recording indicator;
- account menu;
- theme и locale доступны без выхода из рабочего сценария;
- global error/toast region с screen-reader announcements;
- update available indicator для PWA/mobile, если применимо.

### 14.2 Унифицированные состояния data screens

Каждый screen обязан иметь:

- initial loading/skeleton;
- content;
- empty state с одним главным действием;
- offline cached state с last updated;
- recoverable error + Retry;
- permission denied state, где применимо;
- stale/conflict state;
- destructive confirmation;
- success feedback, если действие неочевидно из UI.

Fullscreen spinner без объяснения допускается только на очень коротком first bootstrap. Операции дольше 400 ms показывают progress. Операции дольше 10 s дают понятный stage и возможность безопасно покинуть screen.

### 14.3 Interaction rules

- destructive buttons визуально отделены от primary actions;
- icon-only buttons имеют tooltip на web и semantic label везде;
- повторный tap/click не создает duplicate mutations/jobs;
- optimistic update допускается для rename/settings и откатывается при reject;
- create/delete/merge используют idempotency keys;
- dialogs/modals закрываются Escape на web и platform Back на mobile, кроме необратимого processing state;
- focus после закрытия возвращается к trigger.

## 15. Dialogs

### 15.1 List

Для каждого dialog показываются:

- title;
- дата/время последней активности в locale/timezone пользователя;
- краткий transcript preview, если есть;
- recording/processing indicator;
- local pending, sync conflict или failed state;
- optional duration/utterance count после появления backend fields.

Список сортируется по последней meaningful activity descending, затем стабильным `id`. Search/filter по dialog title является P1; full transcript search выполняется внутри выбранного dialog.

Для больших account backend должен предоставить cursor pagination. До этого frontend может использовать current unpaginated endpoint, но virtualized list и data repository проектируются без предположения, что весь список всегда помещается в память.

### 15.2 Create

- действие New dialog доступно в empty state и app bar;
- title можно ввести сразу или принять localized default с date/time;
- whitespace-only title запрещен;
- maximum 500 characters соответствует backend schema;
- новый UUID генерируется client-side для idempotent/offline create;
- после создания открывается dialog; microphone не запускается автоматически.

### 15.3 Rename

- inline или modal edit в зависимости от layout;
- отправляется `base_version`;
- при 409 показывается server title и варианты: принять server version или повторить свое rename поверх свежей version;
- unknown fields/payload не перезаписываются.

### 15.4 Delete

- confirmation содержит dialog title и предупреждение о transcript/summaries;
- запись текста title для подтверждения не требуется в MVP;
- active recording сначала должна быть остановлена/canceled;
- offline delete попадает в outbox и скрывает dialog как pending deletion с Undo до отправки;
- после server acceptance восстановление возможно только через будущую trash feature, поэтому UI не обещает recoverability.

### 15.5 Media import entry

Import доступен из dialogs list и dialog actions. Пользователь выбирает:

- создать новый dialog из файла;
- добавить результат в выбранный dialog, если backend поддерживает этот режим;
- для multi-file P1: один dialog на файл или один combined dialog.

## 16. Recorder

### 16.1 Основной сценарий

Перед Start должны быть известны account, dialog, device registration, backend capabilities и microphone permission state. Нажатие Start:

1. при необходимости создает/selects dialog;
2. показывает cloud-processing disclosure, если пользователь еще его не видел для текущей policy;
3. запрашивает microphone permission;
4. создает backend transcription session;
5. начинает capture/chunk queue;
6. показывает live meter, elapsed time, source и upload health.

### 16.2 Controls

- Start/Resume;
- Pause;
- Stop and process;
- Cancel session;
- source picker, если доступно несколько microphones;
- optional Add tab/screen audio только при capability support;
- audio diagnostics link при отсутствии сигнала.

Start является явной text+icon primary command. Pause/Resume/Stop могут использовать familiar icons с tooltip. Cancel отделен от Stop, потому что Stop сохраняет и завершает processing, а Cancel прекращает session и может удалить queued audio.

### 16.3 State machine

```text
idle
  -> requesting_permission
  -> creating_session
  -> recording <-> paused
  -> stopping_upload
  -> processing
  -> completed

Любое active state -> recoverable_error -> retry/resume
recording|paused -> canceling -> canceled
permission request -> denied|restricted
```

UI не использует одно слово Loading для разных stages. Отображаемые состояния:

- Ready;
- Waiting for microphone permission;
- Listening;
- Paused;
- Saved locally, waiting for network;
- Uploading N of M;
- Processing N of M;
- Completed;
- Completed with N failed chunks;
- Failed;
- Canceled.

### 16.4 Pause и Stop semantics

- Pause прекращает создание новых audio frames/chunks, но позволяет завершить уже начатый upload;
- Resume продолжает ту же backend session с новым monotonically increasing `sequence_no`;
- Stop закрывает capture, дожидается помещения последнего chunk в durable local queue и вызывает session finish только после подтверждения всех планируемых uploads;
- если network отсутствует, Stop фиксирует local pending state и finish выполняется после upload recovery;
- Cancel требует confirmation, останавливает capture, вызывает backend cancel при возможности и очищает локальные raw chunks после подтверждения/expiry policy;
- закрытие screen не эквивалентно Stop.

### 16.5 Indicators

- input meter с peak/level и текстовым state;
- optional remote/output meter только при фактическом втором source;
- elapsed recording time;
- uploaded/pending chunk counts;
- backend processing progress на основе accepted/completed/failed/empty/pending;
- network/offline badge;
- заметный persistent recording indicator в app shell и OS notification на Android, если это требуется foreground-service rules.

Meter dimensions стабильны и не меняют layout. Пользователь получает No signal warning, если permission выдан, запись идет, но уровень остается ниже threshold в течение configurable interval.

## 17. Transcript / Chat

### 17.1 Отображение

- utterances сортируются по `(started_at, sequence_no, id)` независимо от порядка получения events;
- `self` справа, `remote` слева на wide layout;
- на narrow layout alignment сохраняется, но bubble не уже минимально читаемой ширины;
- показываются speaker name/source, local timestamp, device metadata по demand и processing status;
- timestamps хранятся/получаются с UTC offset и отображаются в user timezone;
- transcript text selectable/copyable;
- URL/deep link к конкретной utterance является P1;
- virtualized rendering обязателен для длинных dialogs.

Transcript read-only в P0, потому что current backend не имеет utterance patch contract. UI не имитирует редактирование, которое не синхронизируется.

### 17.2 Incremental updates

- новые accepted utterances появляются без полного reload;
- reorder buffer не показывает поздний sequence раньше отсутствующего более раннего дольше согласованного timeout;
- после timeout поздний элемент может быть показан с processing gap placeholder;
- WebSocket event является сигналом; окончательное entity state подтверждается local repository/REST sync;
- duplicate events/utterances дедуплицируются по id и server_version;
- scroll остается на позиции, если пользователь читает историю; auto-scroll выполняется только если он уже был около конца.

### 17.3 Search

- поле поиска с debounce 250-400 ms;
- query 1-500 characters;
- count найденных совпадений;
- previous/next navigation;
- highlight не опирается только на цвет;
- Enter/Shift+Enter поддерживают next/previous на web;
- очищение search восстанавливает прежнюю scroll position по возможности;
- zero, loading, offline-unavailable и server error states различаются.

Current backend возвращает не более 200 results и `total` фактически равен числу возвращенных items. Для корректного общего count/pagination требуется расширенный search contract.

### 17.4 Partial failures

Failed/empty chunk не превращается в фиктивную chat bubble. На соответствующем месте timeline показывается compact status marker с Retry details, если retry endpoint доступен. Dialog-level banner сообщает количество failed chunks и не блокирует чтение успешно распознанной части.

## 18. Speakers

### 18.1 List и detail

Показываются:

- display name;
- canonical relation после merge;
- utterance count в текущем dialog;
- total utterance count, если нужен global view;
- voiceprint availability/count без передачи vectors в UI;
- pending sync/conflict state.

Current `SpeakerRead` не содержит counts и current endpoint является account-global. Backend должен добавить безопасные aggregate fields/filter by dialog до реализации полного UX.

### 18.2 Rename

- name 1-255 characters после trim;
- optimistic update с `base_version`;
- conflict resolution аналогично dialog rename;
- default label вроде Speaker 2 локализуется только при display, stable entity name хранится по backend policy.

### 18.3 Merge

- пользователь выбирает минимум два speakers или source + target;
- modal ясно показывает, какое имя останется;
- merge необратим в P0;
- после success transcript обновляет canonical names без полного reload;
- duplicate submit предотвращается operation id;
- conflict требует refresh selection.

### 18.4 Delete label

Формулировка должна говорить «Remove speaker label», а не «Delete conversation». Transcript сохраняется. Подтверждение объясняет, что confirmed speaker profile/voiceprints удаляются согласно backend behavior, а utterance text остается.

### 18.5 Voiceprint consent

- отдельный screen/modal до первого cloud voiceprint action;
- ссылка на versioned policy;
- unchecked explicit confirmation;
- отображается дата и policy version активного consent;
- withdrawal требует confirmation и объясняет: vectors удаляются, transcript отдельно не удаляется;
- raw vector никогда не отображается, не логируется и не попадает в analytics.

## 19. Summaries

### 19.1 Summary contract

Frontend запускает backend job, а не генерирует summary локально. Минимальный результат содержит:

- summary id/version;
- model label или нейтральное service label;
- prompt/policy version;
- source utterance count;
- requested/output language;
- created/completed timestamps;
- Markdown text;
- job state/progress/error.

Current backend принимает полный актуальный transcript через
`POST /v1/dialogs/{id}/summary-jobs` и атомарно возвращает созданный summary.
Flutter-клиент собирает все non-empty utterances в хронологическом порядке,
передает exact text один раз и использует idempotency key, привязанный ко всему
request body. Cached transcript нельзя отправлять при неуспешном fresh GET.
Отдельных async progress/cancel ручек текущий backend пока не предоставляет.

### 19.2 UI

- latest summary открывается по умолчанию;
- version selector показывает дату, язык и source count;
- Generate summary доступен только при наличии non-empty transcript;
- язык summary: Auto/dialog language или один из семи supported languages;
- progress stages: queued, extracting, structuring, finalizing, completed;
- Cancel показывается только если backend предоставляет cancel;
- error содержит safe message, Retry и request id;
- stale summary помечается, если после его создания появились новые utterances;
- Markdown renderer запрещает unsafe HTML/external scripts и делает links явными.

Recommended structure, адаптируемая к output language:

- Brief;
- Main topics;
- Decisions;
- Action items;
- Open questions;
- Risks / important notes.

Кнопка Copy копирует plain/Markdown по выбранному mode. Share на mobile использует system share sheet. Frontend напоминает, что AI summary может ошибаться и должен быть проверен для важных решений.

## 20. Export

### 20.1 Параметры parity с desktop

- formats: `txt`, `md`, `html`, `csv`, `pdf`, `docx`;
- можно выбрать один или несколько formats;
- time: ISO, localized, Unix, none;
- speaker: name, source, name + source, none;
- preview одной строки: date/time / speaker / text;
- selected dialog и non-empty formats валидируются до request.

Параметр desktop `ru` для localized time не переносится буквально: cloud contract должен называться `localized` и использовать выбранные locale/timezone. Legacy mapping выполняется на backend/adapter boundary.

### 20.2 Job UX

- frontend отправляет export job с idempotency key;
- progress: queued, rendering, packaging, ready, expired, failed;
- один artifact скачивается напрямую, несколько - одним archive или последовательным share flow по backend contract;
- web использует browser download без открытия presigned URL в logs/history сверх необходимого;
- mobile сохраняет через platform file picker или share sheet;
- expired URL запрашивается заново без повторного rendering, если backend поддерживает refresh;
- пользователь может уйти со screen и вернуться к job.

До появления backend export endpoint controls могут быть скрыты feature flag. Disabled «скоро» controls внутри production app без объяснимого release plan не считаются готовой функцией.

## 21. Settings, devices и privacy

### 21.1 Profile

- provider/account identity в минимальном объеме;
- entitlement `free` и фактические usage/quota values, когда backend их предоставляет;
- logout;
- delete account entry только после реализации backend contract и legal flow;
- app version/build/environment для diagnostics.

### 21.2 Appearance и language

- theme segmented control: System, Light, Dark;
- language: System + семь explicit languages;
- preview применяется сразу;
- cloud save использует `base_version`, сохраняет unknown `cloud_settings` keys и не затирает preferences другого клиента;
- conflict разрешается field-wise или через refresh-and-retry once.

### 21.3 Devices

Для device показываются name, platform, app version, last seen, current device marker. Revoke требует confirmation. Current device revoke сначала сообщает о немедленном logout. Revoked devices скрыты по умолчанию.

### 21.4 Audio diagnostics

- permission state;
- selected input device, если platform позволяет выбор;
- live test meter без upload и transcription;
- explanation/shortcut к platform settings, где возможно;
- supported capture modes;
- current codec/sample rate/channels из negotiated capabilities;
- cleanup action для failed local audio queue с ясным предупреждением.

### 21.5 Privacy

- cloud processing disclosure;
- raw audio retention statement из versioned policy;
- voiceprint consent status/grant/withdraw;
- local cache size и Clear local cache;
- links to privacy/terms;
- account deletion и user data export после появления endpoints;
- analytics opt-out, если analytics используется.

## 22. Mobile-specific UX

### 22.1 Recording

- P0 recording работает только foreground;
- при уходе app в background применяются platform-specific rules: safe pause или foreground service только если это явно реализовано и разрешено;
- app не обещает запись при locked screen в MVP;
- interruption телефонным звонком, route change Bluetooth/headphones и audio focus loss дают отдельное state/event;
- уже созданные chunks сохраняются в encrypted/account-scoped queue;
- экран не должен гаснуть во время активной foreground recording, если пользователь разрешил это настройкой.

iOS capture audio других apps не входит в MVP. Android playback capture через MediaProjection также не входит в P0. Основной mobile source - microphone; existing media выбирается через system picker.

### 22.2 Permissions

- permission rationale показывается до system dialog только в контексте действия;
- denied once допускает повторный request согласно platform rules;
- permanently denied ведет к Open Settings;
- restricted/parental policy state не предлагает бесконечный Retry;
- file/photos permission не запрашивается шире, чем требует system picker;
- notification permission не запрашивается до появления функции, которой оно нужно.

### 22.3 Native conventions

- Android system Back и predictive back не теряют recording;
- iOS swipe-back disabled только там, где это предотвращает accidental destructive action;
- Safe Area, Dynamic Type/text scaling и keyboard insets поддерживаются;
- share/download используют native sheets;
- deep links открывают нужный dialog после auth;
- cold start, warm start и process restoration покрываются tests.

### 22.4 Store readiness

- localized app name/subtitle/description для семи языков по возможности stores;
- privacy nutrition/data safety forms соответствуют фактической telemetry и cloud processing;
- screenshots не содержат реальных данных;
- microphone usage descriptions конкретны;
- account deletion соответствует store policy до public release;
- release signing/secrets находятся вне repo и CI logs.

## 23. Audio capture, chunking и media import

### 23.1 Разделение ответственности

Frontend:

- получает явное permission;
- захватывает microphone или разрешенный browser source;
- кодирует/сегментирует live audio по server capabilities;
- надежно нумерует, хэширует, временно хранит и загружает chunks;
- показывает capture/upload/processing state;
- удаляет local raw chunk после подтвержденной обработки или terminal cleanup policy.

Backend:

- сообщает supported formats/limits;
- принимает raw media или chunks;
- transcodes media files;
- выполняет STT, diarization/speaker processing и summaries;
- обеспечивает ordering, idempotency, retries и cleanup;
- сохраняет utterances и публикует durable/realtime changes.

### 23.2 Capabilities negotiation

До первой записи frontend получает versioned client configuration. Required endpoint, например `GET /v1/capabilities`, должен вернуть:

- API/minimum client versions;
- feature flags: transcription, media import, screen audio, voiceprints, summary, export;
- supported live codecs/content types;
- preferred sample rate/channels/sample format;
- minimum/target/maximum chunk duration;
- maximum chunk/file size;
- upload URL TTL;
- accepted media extensions/content types;
- raw audio retention policy/version;
- current free quota и usage fields либо ссылку на quota endpoint;
- summary/export job support.

Capabilities кэшируются с TTL, но server error code может принудить refresh. Codec, размеры и retention не hardcode как единственно возможные значения в UI.

### 23.3 Web microphone pipeline

Preferred P0 path:

- `getUserMedia` вызывается только после user gesture;
- Web Audio/AudioWorklet получает frames без записи целого разговора в memory;
- microphone chunks получают `source=self`;
- frames преобразуются в server-preferred mono PCM, начальный target - signed 16-bit little-endian, 16 kHz;
- ресемплирование происходит в worker/worklet и не блокирует UI thread;
- chunks закрываются на безопасных boundaries по negotiated duration; простое energy-based silence detection допускается для границ, но не заменяет backend VAD/STT;
- gaps/pause отражаются timestamps, sequence number не переиспользуется;
- browser original sample rate и final sample rate записываются в diagnostics.

`MediaRecorder` обычно отдает browser-specific containers. Его нельзя использовать как единственный путь, если backend принимает только `wav`, `flac` или `pcm`. Альтернатива - расширить backend codecs; это должно быть подтверждено capabilities и contract tests.

### 23.4 Mobile microphone pipeline

- native audio capture отдает PCM frames через platform adapter;
- audio session/category настроена для spoken audio;
- route changes создают diagnostics event и не сбрасывают sequence;
- encoding/resampling выполняются streaming, без полного WAV в RAM;
- local file chunks создаются atomically: temporary file -> fsync/close -> queued record;
- corrupted/incomplete file не отправляется и показывается как local error.

### 23.5 Chunk protocol

Для каждого chunk:

1. Выделить stable UUID и следующий `sequence_no`.
2. Зафиксировать `source`, `device_name`, `audio_started_at`, `audio_ended_at`, codec, content type, sample rate, channels и expected size.
3. Сохранить local queue record до network request.
4. Вызвать `chunks:prepare`.
5. Выполнить direct `PUT` строго с headers из response.
6. Вычислить SHA-256 streaming и вызвать `complete-upload` с hash/size.
7. После server acceptance отметить chunk uploaded; после terminal processing/cleanup удалить raw local bytes.

`sequence_no` выделяется одним session-wide sequencer для всех параллельных sources, потому что backend требует уникальность `(session_id, sequence_no)`. Microphone и screen/tab tracks не смешиваются в один audio chunk: microphone остается `self`, разрешенный screen/tab audio - `remote`. Timeline дополнительно сортируется по timestamps. Imported mixed media по умолчанию имеет `source=remote`, пока backend не вернет более точную атрибуцию.

Повторная отправка использует тот же chunk UUID. При истекшем/невалидном presigned URL вызывается current `chunks/{chunk_id}:prepare-retry-upload`; новый prepare с новым UUID запрещен, иначе появятся duplicate phrases.

Upload retry policy:

- retry только network errors, timeout, 408, 429 и safe 5xx;
- exponential backoff with jitter;
- учитывать `Retry-After`;
- не retry 4xx validation/auth/quota без изменения состояния;
- concurrent uploads ограничены capabilities/platform/network policy;
- mobile может по умолчанию ограничить large media upload на metered network и спросить пользователя.

### 23.6 Browser screen/tab audio

- доступно только после отдельного user action и native browser chooser;
- UI сначала проверяет `getDisplayMedia`/audio track capability;
- пользователь видит, что именно shared, и может остановить share browser control;
- если audio track отсутствует, recording microphone может продолжиться, а UI сообщает ограничение;
- захват всей system output без screen/tab sharing не обещается;
- Safari/Firefox/embedded browsers могут не поддерживать сценарий; control скрывается или показывает capability explanation.

### 23.7 Media import

Common inputs desktop: `.mkv`, `.mp4`, `.mp3`, `.wav`, `.m4a`, `.ogg`, `.flac`, `.webm`, `.avi`, `.mov`.

Flutter-клиент не обязан встраивать FFmpeg и локально превращать video в PCM. Required backend flow:

1. create media import/session;
2. получить resumable/presigned upload contract;
3. отправить original file;
4. backend проверяет size/type, извлекает audio, режет speaker turns и transcribes;
5. frontend получает stage progress и ordered utterances;
6. original media/raw audio удаляется по retention policy.

Required import states:

- selecting;
- validating;
- waiting for network/Wi-Fi confirmation;
- uploading with bytes/speed/ETA;
- upload paused/resuming;
- extracting audio;
- detecting speech/speakers;
- transcribing N of M;
- saving;
- completed;
- completed with partial failures;
- canceled/failed.

P0: single file. P1: multi-file/folder where platform picker permits. Web folder selection является enhancement и не должна блокировать single-file flow.

### 23.8 Local raw audio lifecycle

- raw bytes существуют только пока нужны для upload/retry;
- filenames не включают dialog title, email или transcript;
- mobile queue шифруется ключом из secure storage;
- web использует origin-scoped storage и Web Crypto where practical, но UI/privacy docs не должны обещать защиту от script running in the same compromised origin;
- logout предлагает удалить pending unsent recordings и по умолчанию удаляет их;
- crash recovery перечисляет найденные pending sessions и не начинает upload в чужой account;
- успешная terminal state запускает local deletion; cleanup повторяется при следующем start, если app был остановлен.

## 24. Backend API integration

### 24.1 Общие правила

- Base path: `/v1`, URL задается environment config;
- JSON UTF-8, timestamps ISO 8601 с timezone/UTC offset;
- UUID не преобразуется в integer;
- mutating requests используют `Idempotency-Key`, где backend его поддерживает;
- API DTO генерируются из committed/stable OpenAPI schema;
- generated files не содержат business logic и воспроизводимы в CI;
- unknown enum/state не должен crash UI: показывается safe generic state и telemetry event;
- client отправляет app version, platform и correlation id headers по согласованному contract;
- network layer редактирует/redacts sensitive headers и URL query перед logging.

### 24.2 Current endpoints

Account/devices:

- `GET /v1/me`;
- `PATCH /v1/me/settings`;
- `GET /v1/devices`;
- `POST /v1/devices`;
- `DELETE /v1/devices/{device_id}`.

Dialogs/domain:

- `GET|POST /v1/dialogs`;
- `GET|PATCH|DELETE /v1/dialogs/{dialog_id}`;
- `GET|POST /v1/dialogs/{dialog_id}/utterances`;
- `GET /v1/dialogs/{dialog_id}/search`;
- `GET|POST /v1/dialogs/{dialog_id}/summaries`;
- `GET|POST /v1/speakers`;
- `PATCH|DELETE /v1/speakers/{speaker_id}`;
- `POST /v1/speakers/merge`.

Voiceprints:

- `GET|POST|DELETE /v1/voiceprint-consent`;
- speaker/utterance voiceprint endpoints существуют, но raw vectors не должны загружаться обычным UI без отдельной необходимости и consent.

Transcription:

- `POST /v1/transcription/sessions`;
- `POST /v1/transcription/sessions/{id}/chunks:prepare`;
- direct object `PUT`;
- `POST /v1/transcription/sessions/{id}/chunks/{chunk_id}:complete-upload`;
- `POST /v1/transcription/sessions/{id}/chunks/{chunk_id}:prepare-retry-upload`;
- `POST /v1/transcription/sessions/{id}:finish`;
- `POST /v1/transcription/sessions/{id}:cancel`;
- `GET /v1/transcription/sessions/{id}`;
- `GET /v1/transcription/sessions/{id}/results`.

Sync/realtime:

- `POST /v1/sync/bootstrap/manifest`;
- `POST /v1/sync/bootstrap/push`;
- `GET /v1/sync/bootstrap/pull`;
- `POST /v1/sync/push`;
- `GET /v1/sync/changes`;
- WebSocket `/v1/events?cursor=...`.

### 24.3 Required backend contracts

Release-blocking для заявленных P0 screens:

- `GET /v1/capabilities` или эквивалент;
- media import original-file upload/job API;
- async GET/cancel/progress contract поверх существующего
  `POST /v1/dialogs/{id}/summary-jobs`, если summary станет долгой операцией;
- `POST /v1/dialogs/{id}/exports` + job/download refresh contract;
- `DELETE /v1/me` для account deletion либо скрытие функции до P1;
- cursor pagination для dialogs и utterances;
- корректный search `total` и pagination/cursors;
- speakers filter/aggregates by dialog;
- usage/quota endpoint или fields;
- retry/reprocess contract для failed STT chunks, если UI предлагает Retry;
- normalized validation/error response для 422;
- feature flags и minimum client version policy.

### 24.4 Error model

Expected application error:

```json
{
  "code": "SYNC_VERSION_CONFLICT",
  "message": "Safe server message",
  "details": {},
  "request_id": "..."
}
```

Frontend отображает localized message по stable `code`; server `message` используется как fallback для diagnostics. `details` не выводится целиком.

Минимальный mapping:

- 400/422 - validation, подсветить поле или показать корректируемую причину;
- 401 - single refresh, затем logout/session expired;
- 403 - permission/consent/entitlement explanation;
- 404 - resource deleted elsewhere, refresh navigation;
- 409 - version/idempotency/device conflict UI;
- 413 - file/chunk too large;
- 429 - quota/rate limit и Retry-After;
- 5xx/network - retryable state без потери local queue.

Request id доступен через «Details»/copy support action, но не занимает основной текст ошибки.

### 24.5 Realtime authentication

Browser WebSocket не может произвольно установить Authorization header. Текущий backend принимает subprotocol `bearer.<access_token>` и `pretty-listener`. Frontend использует этот contract, никогда не помещает access token в URL/query и не логирует negotiated protocols. После token refresh WebSocket переподключается с новым token и последним durable cursor.

События:

- проверяются по `event_id`/cursor;
- неизвестный `event_type` игнорируется с safe telemetry;
- heartbeat/ping поддерживает connection health;
- reconnect имеет exponential backoff, online wake-up и manual Retry;
- после gap/invalid cursor выполняется sync/REST reconciliation.

## 25. Sync, offline и local data

### 25.1 Source of truth

UI читает domain data из local repository. REST/sync/WebSocket обновляют repository; widgets не объединяют ответы вручную. WebSocket - сигнал быстрой доставки, server database и sync change log - durable source of truth.

### 25.2 Device/bootstrap

После login:

1. создать persistent installation id;
2. зарегистрировать/update device;
3. исключить данные другого account;
4. выполнить bootstrap manifest;
5. push только валидные local account operations;
6. pull pages до completion;
7. сохранить cursor atomically;
8. открыть realtime connection;
9. показать shell после minimum viable cached/server state, не обязательно ждать всех страниц большого account.

### 25.3 Outbox

Каждая offline mutation содержит:

- stable operation UUID;
- account/device id;
- entity type/id;
- operation;
- base version;
- payload;
- created/retry timestamps;
- attempt count и last safe error.

Outbox отправляется batches до 500 или меньшего server max. Applied/duplicate удаляются после atomic application server entity+cursor. Conflict/rejected остаются как actionable items и не retry бесконечно.

### 25.4 Offline capability matrix

| Действие | Web | Mobile | Поведение |
|---|---|---|---|
| Читать cached dialogs/transcript | P0 | P0 | показать last sync |
| Create/rename dialog | P0 | P0 | outbox |
| Delete dialog | P0 | P0 | pending + Undo до push |
| Search cached loaded transcript | P1 | P0 | local index/scan; server search unavailable label |
| Start recording offline | ограниченно P1 | P0 | только при достаточном durable storage |
| Continue active recording after disconnect | P0 | P0 | queue chunks, показать storage risk |
| Media import offline | нет | нет | выбрать можно, upload после network |
| Generate summary/export | нет | нет | requires backend |
| Rename/merge speakers | P1 | P0 | outbox/conflict UI |

Если browser не дает persistent storage или quota недостаточна, offline recording не предлагается как надежное. Уже активная запись должна безопасно остановиться до исчерпания storage и сохранить последний complete chunk.

### 25.5 Conflict policy

- rename/settings: показать current server value и user pending value;
- create duplicate: принять server entity по idempotency/entity id;
- delete vs update: server deletion побеждает, UI сообщает, что entity удалена на другом устройстве;
- speaker merge: refresh graph, повторить только после user confirmation;
- transcript/order entities не merge на клиенте по тексту;
- cloud settings обновляются с сохранением unknown keys.

### 25.6 Local storage

Mobile:

- typed SQLite database;
- encryption-at-rest для transcripts/raw queue, ключ в secure storage;
- migrations forward-tested;
- database account-scoped или rows строго partitioned с erase verification.

Web:

- IndexedDB/SQLite-WASM storage abstraction;
- service worker не кэширует API payloads в Cache Storage;
- quota/persistence API используется с graceful fallback;
- access другого signed-in account к старому cache невозможен;
- private/incognito mode limitations обрабатываются без crash.

Logout по умолчанию очищает account-scoped cache и raw queue. Опция retain offline transcript является P2 и требует отдельной threat-model/UX проработки.

## 26. Flutter architecture

### 26.1 Технологические решения

- Flutter stable channel и совместимая stable Dart version, закрепленные в CI/tool-version file;
- Material 3 как базовый component framework с custom ThemeExtensions;
- Riverpod для state/dependency management;
- `go_router` для declarative routing/deep links;
- Dio или эквивалентный mature HTTP client через единый wrapper;
- OpenAPI-generated DTO/client;
- Freezed/json serialization или equivalent generated immutable models;
- Drift/typed SQLite на mobile; web storage за общим repository interface;
- intl/Flutter localization с ARB;
- platform interface для auth, audio, secure storage, local files, share, connectivity и web APIs.

Конкретные package versions фиксируются lockfile. OAuth и audio capture нельзя писать как самодельные protocols без review. До полной реализации выполняются два spikes: OIDC на всех четырех targets и непрерывная 30-minute PCM recording/upload на web/mobile.

### 26.2 Layers

```text
presentation  -> application/use cases -> repositories -> local/remote/platform data sources
```

- presentation не вызывает Dio/database напрямую;
- use cases управляют state transitions и idempotency;
- repositories применяют server/local updates atomically;
- generated DTO не используются как mutable UI state;
- platform-specific imports не просачиваются в shared feature code.

### 26.3 Project structure

```text
frontend/app/
  pubspec.yaml
  lib/
    main.dart
    bootstrap/
    app/
      router/
      theme/
      l10n/
    core/
      api/
      auth/
      database/
      sync/
      telemetry/
      errors/
      platform/
    features/
      onboarding/
      dialogs/
      recorder/
      transcript/
      speakers/
      summaries/
      export/
      settings/
    shared/
      widgets/
      models/
  web/
  android/
  ios/
  test/
  integration_test/
```

Feature folder содержит domain-independent presentation/use cases конкретной функции. Общий `utils.dart` как место несвязанных helpers не допускается.

### 26.4 Environment config

Required values:

- environment name;
- API base URL;
- WebSocket base URL;
- Keycloak issuer/realm;
- web/mobile client id;
- landing/base URLs;
- telemetry DSN/disabled flag;
- build version/commit;
- optional feature-flag bootstrap URL.

Public OIDC client ids не являются secret. Provider secrets, signing keys и admin endpoints не попадают в Flutter/Astro bundles. Production build отказывается
стартовать при demo mode, `DEV_USER`, отсутствующем полном source revision или
публичном HTTP issuer/API URL. Signed Android release дополнительно требует
явных HTTPS endpoints и `pretty-listener-mobile`; эти public values и revision
встраиваются в manifest APK и сверяются перед публикацией.

## 27. Security, privacy и legal requirements

### 27.1 Web security

- HTTPS и HSTS production;
- strict CSP с минимальным `connect-src` для API, Keycloak, WebSocket и object storage;
- запрет inline script где возможно; nonce/hash для неизбежного bootstrap;
- frame-ancestors deny/same-origin по продуктовой необходимости;
- secure referrer policy;
- dependency/SBOM/vulnerability checks в CI;
- auth callback и app HTML не кэшируются shared CDN;
- service worker update и cache keys versioned;
- presigned URLs не попадают в analytics, error reports или long-lived state.

### 27.2 Authorization boundary

Frontend guards улучшают UX, но не считаются security boundary. Backend обязан проверять owner/roles для каждой entity. Client не принимает owner id из route/query как доказательство доступа.

### 27.3 Sensitive data redaction

Запрещено логировать:

- access/refresh/id tokens;
- authorization codes, PKCE verifier, state/nonce;
- transcript/summary content и dialog titles;
- raw audio и local file paths;
- voiceprint vectors;
- email/provider subject;
- presigned URLs/headers;
- full backend error details без allowlist.

Telemetry использует opaque installation/session identifiers, которые можно reset при logout/consent change.

### 27.4 Recording consent

Перед первой записью пользователь видит локализованное напоминание о необходимости соблюдать применимые законы и уведомлять участников. Это acknowledgement не означает, что Pretty Listener получил consent от других участников. Exact legal text утверждается юристом и versioned.

### 27.5 Data deletion

- Delete dialog подтверждается отдельно от Delete account;
- voiceprint withdrawal удаляет vectors, но не transcript;
- Clear local cache не обещает удалить server data;
- Delete account показывает состав удаления, grace period/irreversibility и re-auth requirement по backend policy;
- UI не показывает success до server acceptance;
- pending local uploads пользователя после account deletion уничтожаются.

## 28. Accessibility

Target: WCAG 2.2 AA для landing и web app; mobile следует Android/iOS accessibility guidance.

Обязательно:

- semantic HTML на landing;
- logical heading hierarchy и landmarks;
- skip link;
- полная keyboard navigation;
- visible focus, не скрытый sticky headers;
- screen-reader labels для icon buttons, meters и status changes;
- live region для transcript/progress без озвучивания каждого audio frame;
- touch target минимум 44x44 pt/css px;
- text contrast 4.5:1, large text 3:1, controls/non-text 3:1;
- status не только цветом;
- zoom 200% и text scale 200% без потери действий;
- reduced motion;
- captions/text alternative для landing demo video;
- locale смена обновляет document language;
- form errors связаны с полем и фокусируются после submit;
- dialogs trap focus и возвращают его trigger.

Automated checks дополняются ручной проверкой VoiceOver, TalkBack и desktop screen reader минимум на auth, record, transcript и export flows.

## 29. Performance и resilience

### 29.1 Flutter app targets

- cached shell до usable state: <= 2 s на reference mid-range device без учета OIDC redirect;
- warm navigation между cached screens: <= 200 ms perceived response;
- scroll 10,000 utterances без загрузки всех widgets одновременно и без sustained jank;
- meter rendering не rebuild всего transcript;
- audio processing не выполняется на UI isolate/main thread;
- memory usage остается bounded при 60-minute recording за счет streaming chunks;
- app restart восстанавливает pending queue и active server sessions;
- web tab refresh во время processing не отменяет backend job.

Reference devices/network фиксируются QA до baseline. Performance regression threshold в CI: не более 10% без approved exception.

### 29.2 Network policy

- connect timeout 10 s, request timeout зависит от operation; direct upload имеет отдельный timeout;
- long jobs не удерживают один HTTP request, используют job state/events;
- retry policy centralized;
- connectivity plugin state не считается доказательством internet access;
- при reconnect сначала refresh auth, затем upload queue, sync и WebSocket в определенном порядке;
- backend maintenance отображается отдельным state, если capabilities/status это сообщает.

### 29.3 Failure recovery

Проверяются:

- app killed во время capture/upload;
- browser refresh;
- expired token/upload URL;
- network switches Wi-Fi/mobile/offline;
- out-of-order/duplicate WebSocket events;
- backend restart;
- storage quota exceeded;
- device clock skew;
- partial session failure;
- account revoked с другого device.

## 30. Telemetry и diagnostics

### 30.1 Technical telemetry

Разрешены:

- app start/crash/build/platform;
- screen transition timings без entity names;
- auth stage/error code без token/provider account id;
- session/chunk counts, durations и bytes в агрегированном виде;
- upload/processing latency;
- sync cursor gap/reconnect outcomes;
- stable backend error code/request id;
- feature capability flags.

Не разрешены content payloads, перечисленные в security section.

### 30.2 User diagnostics

Settings предоставляет Copy diagnostics report, содержащий только:

- app/build/platform;
- permission/capability states;
- redacted endpoints hostnames;
- recent safe error codes/request ids;
- queue counts без filenames/dialog titles;
- network/storage status.

Перед share показывается preview. Report не создается скрытно и не загружается без user action.

## 31. Backend и infrastructure prerequisites

Ниже release dependencies, выявленные при сверке с текущим repository.

| Dependency | Current state | Что требуется | Блокирует |
|---|---|---|---|
| Google/Yandex IdP | отсутствуют в realm export | настроить credentials, scopes, linking, localized login | auth release |
| Mobile OIDC client | `pretty-listener-mobile` + exact `http://127.0.0.1:43871/` callback добавлены | physical Android/iOS login acceptance с production issuer | Android/iOS auth release |
| Production web redirects/origins | только local/dev | точные HTTPS URLs | web release |
| Device revoke enforcement | device row помечается revoked, token/session binding не подтвержден | revoke Keycloak session/token access либо согласовать честную semantics | Devices security UX |
| Capabilities API | отсутствует | codecs, limits, flags, policy/quota | reliable recorder/import |
| Original media import | отсутствует как отдельный contract | resumable upload + backend transcode/job | P0 import |
| Summary jobs | synchronous full-transcript create/idempotency реализованы | status/cancel/events при переходе на long-running job | async progress UX |
| Export jobs | target только в backend ТЗ | create/status/artifact URL refresh | Export screen |
| Account deletion | target только в backend ТЗ | re-auth/delete/status policy | store/public privacy release |
| Pagination | list endpoints unpaginated | cursor contracts | large accounts/stable release |
| Search total | current total ограничен returned list | true total + pagination | complete search UX |
| Speaker aggregates | current schema без counts/dialog filter | dialog-aware counts, no vectors | Speakers parity |
| Failed chunk retry | нет user-facing reprocess contract | retry/reprocess or final non-retry UX | retry action |
| Usage/quota read | enforcement есть, read API отсутствует | usage/limit/reset fields | honest free/quota UI |
| Validation errors | FastAPI 422 может отличаться от AppError | единая error envelope | field error UX |
| Object storage CORS | environment dependent | exact origins, PUT headers/methods | browser upload |
| Legal content | production review pending | privacy, terms, recording/voiceprint policies | public release |

Frontend feature flags скрывают недоступные P1 функции, но P0 обещания landing нельзя публиковать до готовности соответствующего backend flow.

## 32. Testing strategy

### 32.1 Static and unit tests

Landing:

- locale dictionaries parity;
- route/canonical/hreflang generation;
- metadata presence and uniqueness;
- internal links;
- theme bootstrap without flash;
- analytics payload allowlist;
- production build contains no staging URLs.

Flutter:

- locale resolution/fallback/System mode;
- theme precedence;
- auth state machine, state/return URL validation;
- DTO serialization and unknown enum handling;
- error-code mapping;
- dialog validation/conflicts;
- recorder state machine;
- monotonically increasing sequence and timestamp handling;
- streaming SHA-256/size confirmation;
- upload retry classification;
- session finish conditions;
- outbox idempotency/conflict transitions;
- WebSocket deduplication/cursor recovery;
- transcript ordering and search navigation;
- speaker merge validation;
- cloud settings unknown-key preservation;
- cache account isolation.

### 32.2 Component/widget/golden tests

Обязательные snapshots в Light/Dark и representative locales:

- landing at 320, 375, 768, 1024, 1440 px;
- hero с longest localized copy;
- auth/loading/error states;
- dialogs empty/list/offline/conflict;
- recorder idle/recording/paused/uploading/processing/failed;
- transcript self/remote/unknown speaker/long text/search highlight;
- speakers list/merge/consent;
- summary empty/progress/version/stale/error;
- export options/progress;
- settings/devices/privacy;
- text scale 200%.

Golden diffs требуют review; массовое обновление baselines без просмотра не допускается.

### 32.3 API contract tests

- generated Flutter client строится из backend OpenAPI;
- schema diff классифицирует breaking changes;
- frontend fixture payloads проходят backend models;
- current endpoints и Required contracts имеют consumer tests;
- object upload CORS/headers проверяются реальным browser test;
- unknown additive fields не ломают decoding;
- server error envelope одинаков для app errors и validation errors.

### 32.4 Integration/E2E web

- localized landing -> Google/Yandex button -> test IdP -> callback -> onboarding;
- intended route restore;
- logout/session expiry;
- create/rename/conflict/delete dialog;
- microphone denied/granted/no signal;
- 10-minute synthetic capture with chunk uploads;
- expired presigned URL retry;
- Stop while offline -> reconnect -> finish;
- out-of-order worker completion -> ordered transcript;
- duplicate event -> one utterance;
- WebSocket disconnect/invalid cursor -> recovery;
- media upload/progress/cancel/partial error;
- speaker rename/merge/consent withdrawal;
- summary/export jobs;
- browser refresh at each long-running stage;
- PWA update and offline fallback.

Real Google/Yandex login выполняется manual smoke на staging/pre-production, потому что external provider automation нестабильна; CI использует контролируемый Keycloak test provider с тем же OIDC flow.

### 32.5 Integration/E2E mobile

- clean install/login/deep-link callback;
- process recreation during auth;
- permission denied/permanently denied/granted;
- recording with screen rotation/background interruption/audio route change;
- network handoff and offline queue;
- force-stop/relaunch recovery;
- file picker/import/share/download;
- two-account logout/login isolation;
- remote device revoke;
- Dynamic Type/TalkBack/VoiceOver critical flows;
- Android/iOS release builds, не только debug.

### 32.6 Audio fixtures

Tests используют короткие versioned fixtures:

- silence;
- single speaker;
- self + remote sources;
- continuous speech across chunk boundary;
- very short utterance;
- unsupported/corrupt media;
- variable sample rates/channels;
- non-Latin speech;
- out-of-order and failed chunks.

Fixtures не содержат персональные данные и имеют documented license/consent.

### 32.7 Accessibility, performance и security tests

- axe/semantic landing checks;
- Flutter semantics tests;
- manual keyboard and screen-reader checklist;
- Lighthouse CI budgets;
- app startup/scroll/recording memory benchmarks;
- dependency and secret scanning;
- CSP test;
- open redirect/state/nonce negative tests;
- token/presigned URL log-redaction tests;
- cache account-isolation tests;
- malformed/deep-link fuzz cases;
- mobile secure storage and backup configuration review.

## 33. CI/CD и release

### 33.1 Pull request checks

- format/lint/analyze;
- landing typecheck/build;
- Flutter analyze/test;
- locale parity;
- generated API diff;
- unit/widget/golden tests;
- web smoke E2E;
- dependency/secret scan;
- documentation links;
- production config guard.

### 33.2 Build artifacts

- immutable landing artifact;
- Flutter Web artifact с hashed assets;
- Android AAB и internal APK;
- iOS archive/IPA through approved signing environment;
- source maps/symbol files загружаются в error tracking с controlled access;
- SBOM и build provenance сохраняются;
- version состоит из semantic product version + build number/commit.

Public download CTA включается только после clean-checkout staging: product
versions совпадают, Android и desktop artifacts подписаны, signer/provenance и
SHA-256 повторно проверены. Обычный landing build не публикует старые binaries
из `public/` и честно показывает unavailable state.

### 33.3 Deployment order

1. backward-compatible backend/API changes;
2. Keycloak clients/providers/config;
3. landing/app staging;
4. automated + manual acceptance;
5. Flutter Web production;
6. landing promises/CTA enablement;
7. phased mobile store rollout;
8. monitoring и rollback window.

Landing и app deploy могут откатываться независимо. Backend не удаляет старый contract до окончания minimum supported client window.

## 34. Acceptance criteria

### 34.1 Landing P0

- unauthenticated user видит красивый, содержательный first viewport с Pretty Listener, пользой, CTA и настоящим product UI;
- страница объясняет transcript, speakers, summary, export, platforms, free entitlement и cloud processing;
- layout не содержит overlap/overflow на 320-1440 px;
- theme следует ОС до manual override и не мигает неверной схемой;
- locale следует browser/OS, unsupported locale -> English;
- все семь direct locale URLs, metadata, canonical/hreflang, sitemap и social preview корректны;
- страница читаема без JavaScript;
- primary CTA приводит в выбранный provider flow;
- Lighthouse/Web Vitals targets выполнены;
- нет неподтвержденных marketing/privacy claims.

### 34.2 Auth/account P0

- Google и Yandex login проходят через Keycloak PKCE на web/Android/iOS;
- cancel, denied, provider error и network error восстановимы;
- intended internal route восстанавливается без open redirect;
- web не хранит tokens в localStorage;
- mobile хранит token material в secure storage;
- logout/revoke прекращает API/WebSocket access и очищает account data;
- login другим account не показывает предыдущий cache.

### 34.3 Core app P0

- пользователь может создать, открыть, переименовать и удалить dialog;
- version conflict не приводит к silent overwrite;
- transcript отображает self/remote, speakers, timestamps и ordered incremental updates;
- длинный dialog остается responsive;
- search имеет count/navigation/zero/error states;
- speakers можно rename/merge/remove label с понятными последствиями;
- summary job создает новую version и показывает progress/error/stale state;
- export создает выбранные formats и скачивается/shares на target platform;
- settings сохраняют System/Light/Dark, System + 7 languages, devices и consent.

### 34.4 Recording/import P0

- microphone не активируется без user action/permission;
- запись создает session и monotonically numbered chunks;
- пользователь различает recording, local queue, uploading и processing;
- Pause/Resume/Stop/Cancel соответствуют описанной semantics;
- expired upload URL восстанавливается без duplicate utterance;
- out-of-order backend results отображаются хронологически;
- disconnect не теряет complete local chunks;
- app/browser restart восстанавливает pending session;
- failed/empty chunks не скрываются и не блокируют successful transcript;
- original media загружается backend без обязательного local FFmpeg;
- local raw audio удаляется после terminal lifecycle.

### 34.5 Sync/offline P0

- device registration и bootstrap работают на fresh install;
- local mutation имеет stable operation id;
- duplicate push/event не создает duplicate entity;
- cursor сохраняется atomically;
- cached data имеет offline/last sync indication;
- conflicts становятся actionable UI states;
- WebSocket reconnect подтверждается durable sync;
- logout удаляет local account cache и pending raw audio по default policy.

### 34.6 Mobile P0

- release build работает на minimum supported Android/iOS;
- foreground microphone recording переживает rotation и обработанные interruptions;
- permissions имеют denied/restricted/settings paths;
- picker/share/deep links используют platform conventions;
- text scale/safe areas/keyboard не перекрывают controls;
- store privacy declarations совпадают с фактическим поведением.

### 34.7 Quality and security P0

- CI checks из раздела 33 зеленые;
- WCAG 2.2 AA critical paths подтверждены;
- tokens, transcript, raw audio, voiceprints и upload URLs отсутствуют в logs/analytics;
- HTTPS/CSP/CORS/redirect restrictions проверены на production config;
- 60-minute recording не приводит к unbounded memory growth;
- crash/restart/network recovery scenarios проходят;
- backend dependencies из раздела 31, нужные для опубликованных функций, закрыты.

## 35. Этапы реализации и gates

### Stage 0. Product/design/API alignment

- утвердить positioning и English/Russian source copy;
- подготовить landing/app wireframes и Light/Dark tokens;
- выполнить OIDC spike для web/Android/iOS;
- выполнить 30-minute audio/upload spike;
- согласовать capabilities, media import, summary/export, pagination и quota contracts;
- утвердить legal drafts.

Gate: нет неизвестных P0 backend contracts; spikes подтверждают выбранный stack.

### Stage 1. Landing foundation

- Astro SSG, locale routes, theme bootstrap;
- header/hero/product proof/sections/FAQ/footer;
- optimized real UI/demo assets;
- SEO/social metadata;
- privacy-safe analytics;
- responsive/accessibility/performance tests.

Gate: landing acceptance выполнен на staging; CTA может вести на staging Keycloak. До готовности Flutter UI допустим только явно временный high-fidelity product prototype; production landing выпускается с реальным staging screenshot/demo.

### Stage 2. Flutter foundation и auth

- app skeleton, routing, tokens, ARB catalogs;
- generated API, repositories, local DB;
- Keycloak PKCE adapters;
- onboarding, account/device registration;
- global error/network/sync shell.

Gate: login/logout/bootstrap работают на web и physical Android/iOS devices.

### Stage 3. Dialog domain и sync

- dialogs CRUD/conflicts;
- transcript rendering/search;
- outbox/bootstrap/incremental sync;
- WebSocket cursor recovery;
- account isolation/offline cached read.

Gate: two-device scenario без duplicate/lost entities.

### Stage 4. Recorder и import

- web/mobile PCM capture adapters;
- permissions/meters/state machine;
- durable chunk queue/presigned upload/hash/retry;
- session progress/results;
- original media import job;
- crash/network/storage recovery.

Gate: end-to-end real backend transcription и 60-minute soak test.

### Stage 5. Speakers, summaries, export, privacy

- speaker aggregate UI/rename/merge/remove;
- voiceprint consent;
- summary jobs/versions;
- export jobs/download/share;
- settings/devices/privacy/quota;
- account deletion when contract ready.

Gate: desktop parity acceptance для cloud functions.

### Stage 6. Hardening и release

- PWA update/offline shell;
- full locale review;
- accessibility/manual device matrix;
- security/performance/resilience tests;
- store assets/declarations;
- phased production rollout, monitoring и rollback drill.

## 36. Definition of Done

Feature считается готовой, только когда:

- UX и all states соответствуют этому ТЗ;
- Light/Dark и compact/medium/expanded layouts реализованы;
- все семь locales имеют строки и reviewed English/Russian source wording;
- accessibility semantics/keyboard behavior добавлены;
- API contract typed, errors mapped, telemetry redacted;
- unit/widget/contract/E2E coverage соответствует риску;
- offline/reconnect behavior определено и проверено;
- screenshots/goldens просмотрены;
- analytics event documented и не содержит content, либо явно отсутствует;
- документация и feature flag обновлены;
- backend dependency закрыта или функция не обещана/не показывается;
- product owner, frontend, backend и QA приняли соответствующий acceptance checklist.

## 37. Решения, требующие подтверждения владельца продукта

Эти пункты не меняют базовую архитектуру, но должны быть закрыты до соответствующего gate:

- production domain и download URLs;
- точная формулировка free quota и reset period;
- утвержденный raw audio retention text;
- company/contact/legal entity для footer и policies;
- разрешен ли create dialog без title и формат default title;
- language policy summaries: selected UI language или detected dialog language по умолчанию;
- нужен ли P1 add-to-existing-dialog import;
- account deletion grace period;
- набор privacy-safe analytics и consent banner по целевым юрисдикциям.

До подтверждения landing использует честные нейтральные формулировки и не публикует числовые quotas/retention claims, кроме уже утвержденных policy values.
