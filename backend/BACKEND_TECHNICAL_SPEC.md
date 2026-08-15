# Pretty Listener Backend

## 1. Статус документа

- Тип: целевое техническое задание.
- Продукт: Pretty Listener Cloud.
- Клиенты: desktop, будущие web и mobile приложения.
- Первая реализация: Python 3.11+, FastAPI, PostgreSQL, Kafka, S3-compatible
  object storage, Keycloak и Kubernetes.
- Модель доступа на первом этапе: бесплатно для всех учётных записей.

## 2. Цели и принципы

1. Desktop-приложение остаётся полностью работоспособным без учётной записи,
   интернета и backend.
2. Cloud включается только после явной авторизации пользователя.
3. После подключения Cloud диалоги синхронизируются между web и всеми
   устройствами одного аккаунта.
4. Распознавание через Cloud не меняет desktop audio pipeline: клиент
   продолжает VAD, diarization и нарезку на конечные audio chunks.
5. Backend не зависит от одного STT-провайдера. Провайдеры заменяются и
   сравниваются без изменения client API.
6. Все mutating-операции, Kafka consumers и callbacks провайдеров идемпотентны.
7. Web и mobile используют те же domain API, что и desktop; отдельный API только
   для UI не создаётся.

## 3. Границы первой версии

В первую production-версию входят:

- учётные записи, browser login и подключение desktop-устройств;
- двусторонняя offline-first синхронизация;
- live и media-file cloud transcription;
- не менее двух provider adapters и fallback между ними;
- админка маршрутизации провайдеров и просмотра jobs;
- синхронизация speaker labels и voiceprints после Cloud Voiceprints Consent;
- история summary и контракты для будущего web-интерфейса.

Не входят: оплата, mobile push notifications, совместное редактирование
диалога в реальном времени, public sharing и долгосрочное облачное хранение raw audio.

## 4. Целевая архитектура

### 4.1 Компоненты

| Компонент | Ответственность |
| --- | --- |
| Keycloak | Логин, password policy, Google/Yandex identity brokering, MFA, roles, sessions |
| Public API | FastAPI REST API для domain data, devices, sync, upload preparation и jobs |
| Realtime gateway | WebSocket events, reconnect by cursor, progress и transcription results |
| Sync service | Change log, conflict resolution, tombstones, bootstrap и device cursors |
| Transcription orchestrator | Проверка jobs, provider routing, retries, timeout и cancellation |
| Provider workers | Адаптеры OpenAI, Gemini и специализированных STT API |
| Result processor | Нормализация текста, ordering, persistence, sync event и client notification |
| Admin API | Provider configuration, routing, experiments, jobs, health и audit |
| PostgreSQL | Source of truth для domain state, sync log, jobs и metadata |
| Kafka | Durable asynchronous command/event transport; audio bytes в Kafka не пишутся |
| S3/MinIO | Временные audio chunks, media uploads и generated exports |
| Redis | WebSocket presence, short-lived rate limits, locks и ephemeral progress cache |

### 4.2 Границы сервисов

Для MVP Public API, Sync service и Admin API могут быть одним modular-monolith image с
отдельными Kubernetes deployments. Transcription workers всегда являются отдельными
процессами. Выделение Python-модуля в отдельный microservice допускается только
при независимой нагрузке, lifecycle или security boundary.

## 5. Авторизация и устройства

### 5.1 Keycloak

- Realm: `pretty-listener`.
- Public clients: `pretty-listener-web`, `pretty-listener-desktop` и
  `pretty-listener-mobile`; все используют Authorization Code + PKCE S256.
- Native mobile client зарегистрирован с точным loopback redirect
  `http://127.0.0.1:43871/`; wildcard ports/paths для него не разрешены.
- Способы входа: email/password, Google, Yandex.
- Роли: `user`, `support`, `platform_admin`.
- Access token: короткоживущий; refresh token: rotation и reuse detection.
- Админам обязательна MFA.

### 5.2 Desktop flow

1. Desktop создаёт PKCE verifier/challenge, `state` и `nonce`.
2. Открывает system browser на Keycloak Authorization Endpoint.
3. Desktop callback: temporary `http://127.0.0.1:{random_port}/callback`, bound
   only to loopback for the duration of a single sign-in attempt.
4. Desktop обменивает code на tokens с PKCE, проверяет `state`, `nonce`, issuer и audience.
5. Refresh token хранится только в Windows Credential Manager, macOS Keychain или
   Linux Secret Service. В settings.json токены не пишутся.
6. После первого входа desktop регистрирует `device_id` и проходит sync bootstrap.

Logout отзывает refresh token и удаляет device session. В web-кабинете можно
посмотреть и отключить любое устройство.

## 6. Domain model

Все cloud-сущности имеют UUIDv7, `owner_id`, `created_at`, `updated_at`, monotonically
increasing `server_version` и nullable `deleted_at`. Timestamps передаются в UTC ISO 8601.

| Сущность | Ключевые поля |
| --- | --- |
| `user_profile` | Keycloak subject, locale, timezone, cloud settings, entitlement |
| `device` | id, owner, platform, app version, name, last_seen_at, revoked_at |
| `dialog` | title, origin_device_id, started_at, updated_at, deleted_at |
| `utterance` | dialog_id, source, sequence_no, timestamps, text, language, speaker_id |
| `speaker` | display_name, canonical_speaker_id, updated_at, deleted_at |
| `speaker_voiceprint` | speaker_id, model/version, encrypted vector, quality, source utterance |
| `utterance_voiceprint` | utterance_id, encrypted vector, quality metadata |
| `voiceprint_consent` | user_id, policy_version, granted_at, withdrawn_at, evidence |
| `dialog_summary` | dialog_id, model, prompt version, text, source count, completed_at |
| `transcription_session` | dialog_id, kind, state, provider route, counters, timestamps |
| `audio_chunk` | session_id, sequence_no, object key, sha256, timing, state, expiry |
| `transcription_attempt` | chunk, provider/model, state, latency, error class, cost metadata |
| `sync_change` | global cursor, owner, entity, operation, version, payload reference |
| `provider_config` | adapter, endpoint, model, capabilities, enabled, secret reference |
| `provider_route` | constraints, priority, weight, timeout, retry/fallback policy |
| `audit_event` | actor, action, target, redacted before/after, request/correlation id |

### 6.1 Desktop mapping

SQLite integer primary keys не меняются. Desktop добавляет:

- `sync_entity_map(entity_type, local_id, cloud_id, server_version, deleted_at)`;
- `sync_outbox(operation_id, entity_type, cloud_id, base_version, operation, payload_json,
  created_at, attempt_count)`;
- `sync_state(device_id, pull_cursor, last_success_at)`.

Outbox записывается в одной SQLite-транзакции с domain-изменением.

## 7. Синхронизация

### 7.1 Bootstrap

1. Client запрашивает server snapshot manifest.
2. Неизвестные локальные entities получают cloud UUID и загружаются batches.
3. Client скачивает отсутствующие server entities.
4. Backend возвращает stable cursor; дальше идёт incremental sync.

Bootstrap возобновляется по page token и не требует повторной загрузки уже
принятых batches.

### 7.2 Incremental sync

- Push принимает до 500 mutations с уникальным `operation_id`.
- Pull возвращает ordered change stream по opaque cursor.
- Один `operation_id` всегда возвращает тот же результат.
- Sync change публикуется transactional outbox-ом после PostgreSQL commit.
- WebSocket уведомляет о новом cursor, но не заменяет durable pull.

### 7.3 Conflicts

- Utterances и summaries append-only; повторный UUID с другим content отклоняется.
- Delete tombstone доминирует над stale update.
- Dialog title и speaker display name изменяются с `base_version`; при conflict
  backend возвращает current value, а client оставляет в outbox явный retry.
- Speaker merge является операцией `merge(source_ids, target_id)`; canonical chains
  сворачиваются на backend.
- Одинаковые timestamps не используются как единственное conflict-основание,
  так как client clocks могут расходиться.

## 8. Cloud transcription pipeline

### 8.1 Протокол клиента

1. Client создаёт transcription session для dialog.
2. Для каждого chunk получает presigned upload URL.
3. Загружает PCM/WAV/FLAC object напрямую в object storage.
4. Подтверждает chunk metadata с SHA-256 и `sequence_no`.
5. Backend публикует Kafka job с object key, но без audio bytes.
6. Client получает progress/result по WebSocket; после reconnect использует cursor
   или REST status.
7. Сохранённый result попадает в обычный sync stream.

### 8.2 Ordering

Chunk содержит `session_id`, `chunk_id`, `sequence_no`, `source`, `device_name`,
`audio_started_at`, `audio_ended_at`, `speaker_id/local_cluster_id`, codec, sample rate и hash.

- Kafka partition key: `session_id`.
- Worker completion order не считается dialog order.
- Result processor сохраняет `sequence_no` и audio timestamps.
- Clients сортируют utterances по `(started_at, sequence_no, id)`.
- Дубли по `chunk_id + attempt generation` не создают вторую utterance.

### 8.3 States

Session: `created -> accepting -> processing -> completed | failed | cancelled`.

Chunk: `prepared -> uploaded -> queued -> processing -> completed | retrying | failed | cancelled`.

Ошибка одного chunk не прекращает остальную session. Session response содержит
completed, failed, empty и pending counters.

## 9. Provider abstraction

Каждый adapter реализует:

```python
class SpeechToTextProvider(Protocol):
    def capabilities(self) -> ProviderCapabilities: ...
    async def healthcheck(self) -> ProviderHealth: ...
    async def transcribe(self, request: ProviderRequest) -> ProviderResult: ...
    async def cancel(self, provider_job_id: str) -> None: ...
```

`ProviderCapabilities` описывает codecs, languages, timestamps, diarization, max duration,
streaming/batch modes и request limits. `ProviderResult` нормализует text, segments, language,
confidence, usage, provider request ID и raw-response reference без секретов.

Router учитывает task kind, language, capabilities, health, timeout, priority, experiment
weight, latency и cost policy. Retry на том же провайдере и fallback на другого являются
разными `transcription_attempt`.

## 10. Kafka contracts

Контракты versioned, описаны Pydantic и JSON Schema. Breaking change создаёт topic v2.

| Topic | Key | Назначение |
| --- | --- | --- |
| `transcription.chunks.v1` | session_id | Принятый audio chunk |
| `transcription.attempts.v1` | chunk_id | Команда provider worker |
| `transcription.results.v1` | session_id | Нормализованный result/error |
| `transcription.deadletter.v1` | chunk_id | Невосстановимая ошибка |
| `domain.changes.v1` | owner_id | Уведомление о sync change |
| `provider.telemetry.v1` | provider_id | Latency, availability, usage и cost metadata |

Обязательные envelope-поля: `event_id`, `event_type`, `schema_version`, `occurred_at`,
`correlation_id`, `causation_id`, `owner_id`, `producer`, `payload`.

Consumers фиксируют processed `event_id` в своей PostgreSQL-транзакции.

## 11. Public API

Base path: `/v1`. JSON по умолчанию. Ошибка имеет `code`, localized `message`, `details`,
`request_id`. Mutating requests принимают `Idempotency-Key`.

### 11.1 Account и devices

- `GET /me`
- `GET /me/usage`
- `PATCH /me/settings`
- `GET /devices`
- `POST /devices`
- `DELETE /devices/{device_id}`
- `POST /voiceprint-consent`
- `DELETE /voiceprint-consent`
- `DELETE /me`

### 11.2 Sync

- `POST /sync/bootstrap/manifest`
- `POST /sync/bootstrap/push`
- `GET /sync/bootstrap/pull?page_token=...`
- `POST /sync/push`
- `GET /sync/changes?cursor=...&limit=...`

### 11.3 Dialog domain

- `GET|POST /dialogs`
- `GET|PATCH|DELETE /dialogs/{dialog_id}`
- `GET|POST /dialogs/{dialog_id}/utterances`
- `GET /dialogs/{dialog_id}/search?q=...`
- `GET|POST /dialogs/{dialog_id}/summaries`
- `POST /dialogs/{dialog_id}/summary-jobs`
- `POST /dialogs/{dialog_id}/exports`
- `GET /speakers`
- `PATCH|DELETE /speakers/{speaker_id}`
- `POST /speakers/merge`

### 11.4 Transcription

- `POST /transcription/sessions`
- `POST /transcription/sessions/{id}/chunks:prepare`
- `POST /transcription/sessions/{id}/chunks/{chunk_id}:complete-upload`
- `POST /transcription/sessions/{id}:finish`
- `POST /transcription/sessions/{id}:cancel`
- `GET /transcription/sessions/{id}`
- `GET /transcription/sessions/{id}/results`
- `GET /events?cursor=...` with WebSocket upgrade

### 11.5 Admin

Admin API доступен только `platform_admin` на отдельном hostname.

- `/v1/admin/providers`
- `/v1/admin/routes`
- `/v1/admin/experiments`
- `/v1/admin/jobs`
- `/v1/admin/provider-health`
- `/v1/admin/audit`

## 12. Admin panel и secrets

Admin может:

- включать/отключать provider/model;
- менять endpoint, timeout, max attempts, priority и routing weight;
- настраивать cohorts и A/B experiments;
- запускать healthcheck;
- видеть latency, errors, usage, queue lag и estimated cost;
- повторять или отменять jobs.

API keys лежат только в Kubernetes Secrets. `provider_config` хранит namespace,
secret name и key name. Admin UI не читает и не показывает secret value. Ротация ключа
выполняется deployment-оператором. Все admin mutations пишут audit event.

## 13. Voiceprints и privacy

Cloud voiceprints включаются один раз отдельным явным подтверждением. После него
все speaker и utterance voiceprints синхронизируются без повторных вопросов.

Обязательно:

- consent отделён от Terms of Service и имеет versioned evidence;
- пользователь подтверждает, что имеет законное основание для записи и
  обработки голосов участников;
- vectors шифруются application-level envelope encryption; master key поступает
  из Kubernetes Secret;
- voiceprints не используются для авторизации или принятия значимых решений;
- withdrawal удаляет cloud voiceprints и отключает их повторную загрузку;
- account deletion удаляет domain data и objects с контролируемым audit trail;
- production launch блокируется до юридической проверки consent и retention policy.

Raw audio удаляется сразу после terminal job state. Bucket lifecycle удаляет любой
оставшийся audio object не позднее 24 часов.

## 14. Security

- TLS обязателен для всех external и service-to-service connections.
- Каждый PostgreSQL query и object key scoped по authenticated `owner_id`.
- Object storage не public; presigned URL короткоживущий и ограничен размером.
- Upload проверяет MIME, codec, size, duration и SHA-256.
- Per-user/device rate limits и quotas применяются до Kafka publish.
- Логи не содержат tokens, provider keys, raw voiceprints и presigned query strings.
- PostgreSQL backups зашифрованы и периодически проверяются restore test-ом.
- NetworkPolicy запрещает worker access к Keycloak/admin API и лишним namespaces.

## 15. Kubernetes и deployment

Манифесты и Helm values хранятся в repository `infra/`.

- Namespaces: `pretty-listener-system`, `pretty-listener-data`, `pretty-listener-app`.
- Deployments имеют readiness/liveness/startup probes, resource requests/limits и PDB.
- API масштабируется HPA; workers - KEDA по Kafka lag.
- Каждый provider adapter может иметь отдельный deployment и concurrency limit.
- CPU/GPU workers используют разные node pools, taints, tolerations и node selectors.
- PostgreSQL migrations выполняются одноразовым Alembic Job до rollout API.
- Для Kafka предпочтителен Strimzi; для PostgreSQL - operator-managed cluster.
- Production и staging имеют разные clusters/accounts и secrets.

## 16. Observability

- OpenTelemetry traces передают `correlation_id` через HTTP, Kafka и provider calls.
- Prometheus: request rate/error/latency, Kafka lag, active sessions, chunks by state,
  provider latency/errors, retries, fallback count, object-storage age и sync conflicts.
- Structured logs имеют request/event/job/device IDs, но не content transcript/audio.
- Alerts: API availability, Kafka lag, DLQ growth, provider outage, stuck jobs, failed object cleanup,
  PostgreSQL replication/backup и Keycloak login failures.
- Admin dashboard показывает quality/latency/cost по provider/model и experiment cohort.

## 17. Web и mobile readiness

- OpenAPI является source of truth для generated TypeScript/Kotlin/Swift clients.
- Поиск, export, speakers, summary и dialogs доступны через API, а не только desktop SQLite.
- Browser/mobile audio capture может создавать те же transcription sessions.
- UI theme/language preferences могут храниться в `user_profile`, но client-specific layout
  settings остаются локальными.
- Общий Pretty Listener logo используется как web favicon, PWA/mobile icon и
  product identity.

## 18. Billing readiness

Первая версия выдаёт всем `free` entitlement без жёсткой оплаты. При этом схема
сразу содержит `entitlement`, `usage_ledger` и quota checks. Ledger пишет seconds,
requests, input bytes, input/output tokens, operation, provider/model и estimated
provider cost. Платёжный провайдер и денежные списания не входят в MVP.

Для optional desktop Cloud `GET /v1/me/usage` возвращает единый месячный snapshot:
audio в bytes и summary в tokens. `POST /v1/dialogs/{dialog_id}/summary-jobs` принимает
полный transcript одним JSON-полем, вызывает настроенный OpenAI-compatible
`/chat/completions`, сохраняет summary в domain/sync stream и записывает input/output
tokens в `usage_ledger`. Повтор с тем же `Idempotency-Key` возвращает сохранённый
результат без повторного списания. Quota errors содержат `fallback: local`, чтобы
desktop оставался работоспособным без Cloud.

## 19. Тестирование

### 19.1 Unit и contract

- provider adapters проходят общий contract suite;
- Kafka payloads валидируются по versioned schemas;
- sync conflict rules проверяются для каждого entity type;
- authorization tests не допускают cross-user object access;
- encryption/consent tests не позволяют upload voiceprints without active consent.

### 19.2 Integration

- Keycloak PKCE login, refresh rotation, revoke device и Google/Yandex account linking;
- bootstrap и incremental sync между web и двумя offline desktop devices;
- duplicate mutations/events/callbacks не создают duplicate entities;
- out-of-order worker completion возвращает диалог в правильном sequence;
- provider timeout/retry/fallback и DLQ;
- WebSocket disconnect/reconnect без потери results;
- object cleanup после success, failure, cancellation и 24-hour lifecycle;
- consent withdrawal удаляет vectors, но не transcript без отдельного delete request.

### 19.3 Load и resilience

- API и Kafka выдерживают целевой concurrent-session profile;
- KEDA увеличивает workers по lag и корректно scale-to-minimum;
- restart API, worker, Kafka broker и PostgreSQL failover не теряют accepted job;
- отказ одного провайдера не останавливает здоровые routes;
- sync change log и object storage проверяются на длительный offline period.

## 20. Этапы реализации

1. **Foundation:** monorepo skeleton, FastAPI, PostgreSQL/Alembic, OpenAPI, local development
   stack, CI checks и base observability.
2. **Identity and sync:** Keycloak, desktop PKCE, devices, UUID mapping, bootstrap, incremental sync,
   conflict tests и two-device acceptance.
3. **Cloud STT:** object upload, Kafka pipeline, one provider adapter, ordering, progress и cleanup.
4. **Provider platform:** second adapter, routing, fallback, admin API/UI, experiments и telemetry.
5. **Voiceprints and summaries:** consent, encrypted vectors, cross-device speaker data, summary jobs.
6. **Web parity:** dialogs, chat, speakers, search, export, summary и media upload в web frontend.
7. **Mobile and billing:** mobile client contracts, notifications, production entitlement/quota policy и
   платёжная интеграция.

## 21. Production acceptance

Production rollout допускается, когда:

- desktop продолжает работать без Cloud;
- login и logout не требуют передачи password desktop-приложению;
- диалог, созданный offline на одном desktop, появляется в web и на втором desktop;
- cloud transcription возвращает текст в правильном порядке при out-of-order workers;
- accepted chunks не теряются при restart, а duplicate delivery не дублирует фразы;
- админ может сменить provider route без client release;
- raw audio отсутствует после TTL, а secrets не попадают в DB, API и logs;
- проведены restore, security, load и legal/privacy checks;
- dashboards, alerts, runbooks и rollback procedure готовы до первого пользователя.
