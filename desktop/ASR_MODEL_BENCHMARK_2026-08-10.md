# Сравнение ASR-алгоритмов — 10 августа 2026

## Вывод

Единственного оптимального backend для всех языков и длительностей нет.

- Английские встречи до 300 с: `Parakeet TDT v3 Q8 dual-pass` — whole-file и 29 с core + 0,5 с context; без эталона выбирается гипотеза с большим числом нормализованных слов.
- Длинные английские файлы: `Parakeet TDT v3 Q8`, 59 с core + 0,5 с context. Это лучший баланс WER, cpWER, скорости и RAM.
- Русский accuracy-профиль: пока `Whisper Turbo int8`; Parakeet целесообразен как fast-профиль.
- `Distil-Whisper large-v3.5` улучшает Turbo, но уступает Parakeet.

Автоматическое production-включение Parakeet пока заблокировано: нужны desktop-упаковка runtime, UI activity projection и безопасная обработка дублей на швах.

## Модели и среда

- CPU: AMD, 8 ядер / 16 потоков, AVX2.
- RAM: 14 GiB.
- Turbo: `mobiuslabsgmbh/faster-whisper-large-v3-turbo@0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf`, faster-whisper 1.2.1, CTranslate2 4.8.1, CPU/int8.
- Distil: `distil-whisper/distil-large-v3.5-ct2@9793ccc07920e0f830e1dba0343efcdf0ef8c903`, `model.bin` SHA-256 `c58b88b8585ffcd2135fddaaf421ce72cb223b32edea70d156aed1dea319a119`, 1,51 GB, MIT, English-only.
- Parakeet: `nvidia/parakeet-tdt-0.6b-v3@541d1f99c6b0c3cd0b11a95167540bb8edefd82b`, Q8 GGUF SHA-256 `e3880d0aaaaf2c308ea2c35016b2b895c423eb3fda924c1b463d1c19b7f4d32e`, 714 MB, CC BY 4.0, 25 языков.
- Parakeet runtime: NeMo-Speech.cpp `5be7bfb104802131e61fe679b3f1401b27270216`, Apache 2.0, CPU, concurrency 1. Локальная сборка прошла тесты на GCC 11, но upstream требует GCC 13+, поэтому release-runtime нужно собирать отдельно.
- Диаризация: pyannote Community-1 `3533c8cf8e369892e6b79ff1bf80f7b0286a54ee`.

## AMI15 development: 15 × 75 с, 3548 слов

| Алгоритм | WER | S / D / I | cpWER | UI DER raw | UI DER masked | RTF | Peak RSS |
|---|---:|---:|---:|---:|---:|---:|---:|
| Turbo chunks 29+0,5 | 30,55% | 184 / 879 / 21 | 45,63% | 14,21% | 12,72% | 0,403 | 1430 MB |
| Turbo whole, no previous text | 31,43% | 203 / 885 / 27 | 45,66% | 14,96% | — | 0,325 | 1352 MB |
| Distil chunks 29+0,5 | 29,62% | 191 / 830 / 30 | 45,18% | 16,85% | 12,28% | 0,295 | 1237 MB |
| Distil whole | 30,02% | 200 / 836 / 29 | 46,45% | 17,16% | 11,90% | 0,250 | 1289 MB |
| Parakeet chunks 29+0,5 | 26,72% | 203 / 706 / 39 | 42,93% | 18,73% | 14,60% | 0,110 | 928 MB |
| Parakeet whole | 25,73% | 186 / 694 / 33 | 42,67% | 19,25% | 13,32% | 0,123 | 1238 MB |
| **Parakeet dual max-words** | **24,32%** | 210 / 612 / 41 | **41,71%** | 16,02% | **11,82%** | **0,233** | 1238 MB |

Dual-pass снизил WER относительно лучшего Turbo на 6,23 п.п., уменьшил число удалений на 30,4% и остался быстрее Turbo на 42%. Он дал 12 побед, 0 ничьих, 3 поражения; максимальная пофайловая регрессия +3,11 п.п.

Правило `max-words` найдено на AMI15, поэтому его итоговая проверка сделана отдельно.

## Confirmatory AMI5 holdout: 5 × 75 с, 1125 слов

Панель заморожена до ASR. Встречи, series, participant-components и global participant IDs не пересекаются с AMI15, IS1009 и семействами `ES2002*`, `ES2004*`, `IS1009*`. Manifest SHA-256: `8f2aa688021bfdb9ce66dd20fb7cded9dce6d5ac04f484ac8c567adde5faad61`.

| Метрика | Parakeet dual | Turbo chunks | Разница |
|---|---:|---:|---:|
| WER | **21,96%** | 25,33% | **−3,38 п.п.** |
| S / D / I | 57 / 174 / 16 | 55 / 222 / 8 | +2 / **−48** / +8 |
| cpWER | **37,96%** | 40,53% | **−2,58 п.п.** |
| UI DER raw | 17,75% | **16,54%** | +1,21 п.п. |
| UI DER masked | **14,68%** | 15,94% | **−1,26 п.п.** |
| RTF | **0,236** | 0,366 | **−35,3%** |
| Boundary duplicates | 6 | 0 | +6 |

Dual-pass: 4 победы, 0 ничьих, 1 поражение; максимальная регрессия +2,22 п.п. WER. Его WER всего на 0,18 п.п. хуже недостижимого oracle, который знает эталон.

## Pooled English: 20 уникальных клипов

Повторы одних и тех же клипов не считаются независимыми наблюдениями.

| Метрика | Parakeet dual | Turbo chunks | Разница |
|---|---:|---:|---:|
| WER | **23,75%** | 29,30% | **−5,54 п.п.** |
| S / D / I | 267 / 786 / 57 | 239 / 1101 / 29 | +28 / **−315** / +28 |
| cpWER | **40,81%** | 44,40% | **−3,60 п.п.** |
| UI DER raw | 16,46% | **14,81%** | +1,65 п.п. |
| RTF | **0,234** | 0,394 | **−40,6%** |

Paired bootstrap по 20 unique clips, 200 000 итераций, seed 20260810, stratified by panel origin:

- ΔWER: −5,54 п.п., 95% CI `[−7,86; −3,30]`;
- relative error reduction: 18,92%, CI `[11,35%; 26,83%]`;
- relative deletion reduction: 28,61%, CI `[18,89%; 38,74%]`;
- ΔcpWER: −3,60 п.п., CI `[−5,66; −1,70]`.

## Длинная запись: 360 с, 1205 слов

| Профиль | WER | cpWER | UI DER raw | RTF | Peak RSS |
|---|---:|---:|---:|---:|---:|
| Parakeet whole | **24,40%** | 32,20% | 11,23% | 0,223 | 4096 MB |
| **Parakeet 59+0,5** | 24,98% | **30,79%** | **10,16%** | **0,123** | **1135 MB** |
| Parakeet 119+0,5 | 24,81% | 31,95% | 13,06% | 0,143 | 1571 MB |
| Parakeet 29+0,5 | 28,22% | 34,77% | 14,39% | 0,116 | 920 MB |
| Turbo 29+0,5 | 26,89% | 34,19% | 9,67% | 0,579 | — |

Whole-file даёт минимальный WER, но потребил 4,10 ГБ на всего шести минутах. Профиль 59+0,5 потерял 0,58 п.п. WER, но снизил RAM в 3,6 раза и улучшил cpWER/UI DER. Он выбран как long-file профиль.

## Русский VoxForge18 sanity A/B

Панель заморожена до inference: 18 разных contributors, 212,90 с, 324 слова, короткая чистая read speech.

| Метрика | Parakeet | Turbo | Лучше |
|---|---:|---:|---|
| WER | 14,51% | **12,96%** | Turbo на 1,54 п.п. |
| S / D / I | 43 / 1 / 3 | **39 / 2 / 1** | Turbo, 42 ошибки против 47 |
| Файлы W / T / L Parakeet vs Turbo | 4 / 7 / 7 | — | Turbo |
| RTF | **0,106** | 0,549 в среднем | Parakeet примерно в 5,2× быстрее |
| Peak RSS | **877 MB** | 1632 MB | Parakeet |

Turbo прогнан трижды: текст, timestamps и WER совпали. Русская панель мала и не содержит встреч, шума, overlap и code-switching; она не доказывает общее превосходство Turbo на всём русском домене.

## UI activity projection и дубли

Текущая UI-реплика считает bounding span между первым и последним словом непрерывной речью, даже если между словами другой Community-turn. Это завышает raw UI DER.

Проверенная conservative projection делит activity по exclusive Community-компонентам одного speaker cluster, склеивает только gaps ≤0,5 с и clamp'ит display interval. Она не меняе текст, WER, cpWER, speaker cluster и порядок слов.

После неё Parakeet dual UI DER снизился:

- AMI15: 16,02% → 11,82%, у Turbo 14,21% → 12,72%;
- confirm5: 17,75% → 14,68%, у Turbo 16,54% → 15,94%.

Шовные дубли остаются: 7 токенов на AMI15 и 6 на confirm5 после текущей production-dedupe. Без эталона их нельзя просто удалить: точно такие же timestamps имеют настоящие повторы `this this`, `T T`, `one one`.

## Целостность и тесты

- Parakeet AMI15: 3 повтора обоих режимов; текст, word timestamps, attribution и метрики совпали полностью.
- Полный desktop test suite: 373/373 OK.
- `git diff --check`: OK.
- Независимый audit входов, hashes, provenance и агрегации: 197/197 checks OK.

## Артефакты

- Parakeet 3× AMI15: `/home/pc/.local/share/pretty_listener/benchmarks/asr-models-2026-08-10/parakeet-tdt-v3-q8-en-r3-v3`.
- Parakeet confirm5: `/home/pc/.local/share/pretty_listener/benchmarks/asr-models-2026-08-10/parakeet-tdt-v3-q8-en-confirm5-v1`.
- Turbo confirm5: `/home/pc/.local/share/pretty_listener/benchmarks/asr-models-2026-08-10/turbo-en-confirm5-v1`.
- Parakeet long 60/120: `/home/pc/.local/share/pretty_listener/benchmarks/asr-models-2026-08-10/parakeet-tdt-v3-q8-en-long-60-120-v2`.
- Russian A/B: `/home/pc/.local/share/pretty_listener/benchmarks/russian-asr-results-2026-08-10`.
- Машиночитаемый independent audit: `/tmp/final_asr_selection_report.json`.
