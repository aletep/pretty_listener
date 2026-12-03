import 'dart:convert';
import 'dart:typed_data';

import 'package:crypto/crypto.dart';
import 'package:dio/dio.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:uuid/uuid.dart';

import '../core/app_config.dart';
import '../models/models.dart';

abstract interface class PrettyListenerRepository {
  bool get isDemo;

  Future<List<ConversationDialog>> listDialogs();
  Future<ConversationDialog> getDialog(String id);
  Future<ConversationDialog> createDialog(String title, {DateTime? startedAt});
  Future<ConversationDialog> renameDialog(
    ConversationDialog dialog,
    String title,
  );
  Future<void> deleteDialog(String id);

  Future<List<Utterance>> listUtterances(String dialogId);
  Future<List<Utterance>> searchUtterances(String dialogId, String query);

  Future<List<Speaker>> listSpeakers();
  Future<Speaker> createSpeaker(String name);
  Future<Speaker> renameSpeaker(Speaker speaker, String name);
  Future<void> deleteSpeaker(String id);
  Future<Speaker> mergeSpeakers(List<String> sourceIds, String targetId);

  Future<bool> getVoiceprintConsent();
  Future<void> setVoiceprintConsent(bool enabled);

  Future<List<DialogSummary>> listSummaries(String dialogId);
  Future<DialogSummary> generateSummary(String dialogId);

  Future<TranscriptionSession> createTranscriptionSession(
    String dialogId, {
    required String kind,
    String? language,
  });
  Future<void> uploadAudioChunk({
    required TranscriptionSession session,
    required int sequenceNo,
    required Uint8List bytes,
    required DateTime startedAt,
    required DateTime endedAt,
    required String codec,
    required String contentType,
    required int sampleRate,
    int channels = 1,
    String source = 'self',
    String? deviceName,
  });
  Future<void> finishTranscription(TranscriptionSession session);
}

class RestPrettyListenerRepository implements PrettyListenerRepository {
  RestPrettyListenerRepository(
    AppConfig config,
    this._preferences,
    Future<String?> Function() accessToken, {
    Dio? dio,
    Dio? uploadDio,
  }) : _config = config,
       _uploadDio =
           uploadDio ??
           Dio(
             BaseOptions(
               connectTimeout: const Duration(seconds: 12),
               receiveTimeout: const Duration(seconds: 30),
               sendTimeout: const Duration(minutes: 2),
             ),
           ),
       _dio =
           dio ??
           Dio(
             BaseOptions(
               baseUrl: config.apiBaseUrl.replaceFirst(RegExp(r'/$'), ''),
               connectTimeout: const Duration(seconds: 12),
               receiveTimeout: const Duration(seconds: 30),
               sendTimeout: const Duration(minutes: 2),
               headers: const {'Accept': 'application/json'},
             ),
           ) {
    _dio.interceptors.add(
      InterceptorsWrapper(
        onRequest: (options, handler) async {
          if (_config.usesDevelopmentHeader) {
            options.headers['X-Dev-User'] = _config.devUser;
          } else {
            final token = await accessToken();
            if (token != null) {
              options.headers['Authorization'] = 'Bearer $token';
            }
          }
          handler.next(options);
        },
      ),
    );
  }

  static const _dialogsCache = 'pl_cache_dialogs_v1';
  final AppConfig _config;
  final SharedPreferences _preferences;
  final Dio _dio;
  final Dio _uploadDio;
  bool _disposed = false;

  void dispose() {
    _disposed = true;
    _dio.close(force: true);
    _uploadDio.close(force: true);
  }

  final Uuid _uuid = const Uuid();

  @override
  bool get isDemo => false;

  @override
  Future<List<ConversationDialog>> listDialogs() async {
    try {
      final response = await _dio.get<List<dynamic>>('/v1/dialogs');
      final items =
          _list(response.data).map(ConversationDialog.fromJson).toList()
            ..sort((a, b) => b.startedAt.compareTo(a.startedAt));
      if (!_disposed) {
        await _preferences.setString(
          _dialogsCache,
          jsonEncode(items.map((item) => item.toJson()).toList()),
        );
      }
      return items;
    } on DioException catch (error) {
      final cached = _preferences.getString(_dialogsCache);
      if (cached != null) {
        final decoded = jsonDecode(cached) as List<dynamic>;
        return decoded
            .map((item) => ConversationDialog.fromJson(_map(item)))
            .toList();
      }
      throw _repositoryError(error);
    }
  }

  @override
  Future<ConversationDialog> getDialog(String id) async {
    try {
      final response = await _dio.get<Map<String, dynamic>>('/v1/dialogs/$id');
      return ConversationDialog.fromJson(response.data!);
    } on DioException catch (error) {
      throw _repositoryError(error);
    }
  }

  @override
  Future<ConversationDialog> createDialog(
    String title, {
    DateTime? startedAt,
  }) async {
    try {
      final response = await _dio.post<Map<String, dynamic>>(
        '/v1/dialogs',
        data: {
          'id': _uuid.v4(),
          'title': title.trim(),
          'started_at': (startedAt ?? DateTime.now()).toUtc().toIso8601String(),
        },
      );
      return ConversationDialog.fromJson(response.data!);
    } on DioException catch (error) {
      throw _repositoryError(error);
    }
  }

  @override
  Future<ConversationDialog> renameDialog(
    ConversationDialog dialog,
    String title,
  ) async {
    try {
      final response = await _dio.patch<Map<String, dynamic>>(
        '/v1/dialogs/${dialog.id}',
        data: {'title': title.trim(), 'base_version': dialog.serverVersion},
      );
      return ConversationDialog.fromJson(response.data!);
    } on DioException catch (error) {
      throw _repositoryError(error);
    }
  }

  @override
  Future<void> deleteDialog(String id) async {
    try {
      await _dio.delete<void>('/v1/dialogs/$id');
    } on DioException catch (error) {
      throw _repositoryError(error);
    }
  }

  @override
  Future<List<Utterance>> listUtterances(String dialogId) async {
    final cacheKey = 'pl_cache_utterances_$dialogId';
    try {
      return await _fetchUtterances(dialogId, cacheKey: cacheKey);
    } on DioException catch (error) {
      final cached = _preferences.getString(cacheKey);
      if (cached != null) {
        return (jsonDecode(cached) as List<dynamic>)
            .map((item) => Utterance.fromJson(_map(item)))
            .toList()
          ..sort(_utteranceOrder);
      }
      throw _repositoryError(error);
    }
  }

  @override
  Future<List<Utterance>> searchUtterances(
    String dialogId,
    String query,
  ) async {
    if (query.trim().isEmpty) return listUtterances(dialogId);
    try {
      final response = await _dio.get<Map<String, dynamic>>(
        '/v1/dialogs/$dialogId/search',
        queryParameters: {'q': query.trim(), 'limit': 200},
      );
      return _list(response.data?['items']).map(Utterance.fromJson).toList()
        ..sort(_utteranceOrder);
    } on DioException catch (error) {
      throw _repositoryError(error);
    }
  }

  @override
  Future<List<Speaker>> listSpeakers() async {
    try {
      final response = await _dio.get<List<dynamic>>('/v1/speakers');
      return _list(response.data).map(Speaker.fromJson).toList()
        ..sort((a, b) => a.displayName.compareTo(b.displayName));
    } on DioException catch (error) {
      throw _repositoryError(error);
    }
  }

  @override
  Future<Speaker> createSpeaker(String name) async {
    try {
      final response = await _dio.post<Map<String, dynamic>>(
        '/v1/speakers',
        data: {'id': _uuid.v4(), 'display_name': name.trim()},
      );
      return Speaker.fromJson(response.data!);
    } on DioException catch (error) {
      throw _repositoryError(error);
    }
  }

  @override
  Future<Speaker> renameSpeaker(Speaker speaker, String name) async {
    try {
      final response = await _dio.patch<Map<String, dynamic>>(
        '/v1/speakers/${speaker.id}',
        data: {
          'display_name': name.trim(),
          'base_version': speaker.serverVersion,
        },
      );
      return Speaker.fromJson(response.data!);
    } on DioException catch (error) {
      throw _repositoryError(error);
    }
  }

  @override
  Future<void> deleteSpeaker(String id) async {
    try {
      await _dio.delete<void>('/v1/speakers/$id');
    } on DioException catch (error) {
      throw _repositoryError(error);
    }
  }

  @override
  Future<Speaker> mergeSpeakers(List<String> sourceIds, String targetId) async {
    try {
      final response = await _dio.post<Map<String, dynamic>>(
        '/v1/speakers/merge',
        data: {'source_ids': sourceIds, 'target_id': targetId},
      );
      return Speaker.fromJson(response.data!);
    } on DioException catch (error) {
      throw _repositoryError(error);
    }
  }

  @override
  Future<bool> getVoiceprintConsent() async {
    try {
      await _dio.get<Map<String, dynamic>>('/v1/voiceprint-consent');
      return true;
    } on DioException catch (error) {
      if (error.response?.statusCode == 404) return false;
      throw _repositoryError(error);
    }
  }

  @override
  Future<void> setVoiceprintConsent(bool enabled) async {
    try {
      if (enabled) {
        await _dio.post<Map<String, dynamic>>(
          '/v1/voiceprint-consent',
          data: {
            'policy_version': '2026-01',
            'evidence': {
              'surface': 'flutter-client',
              'confirmed_at': DateTime.now().toUtc().toIso8601String(),
            },
            'legal_basis_confirmed': true,
          },
        );
      } else {
        await _dio.delete<void>('/v1/voiceprint-consent');
      }
    } on DioException catch (error) {
      throw _repositoryError(error);
    }
  }

  @override
  Future<List<DialogSummary>> listSummaries(String dialogId) async {
    try {
      final response = await _dio.get<List<dynamic>>(
        '/v1/dialogs/$dialogId/summaries',
      );
      return _list(response.data).map(DialogSummary.fromJson).toList()
        ..sort((a, b) => b.completedAt.compareTo(a.completedAt));
    } on DioException catch (error) {
      throw _repositoryError(error);
    }
  }

  @override
  Future<DialogSummary> generateSummary(String dialogId) async {
    try {
      // Summary input must reflect the current server transcript. The cached
      // fallback used by the read-only transcript screen can be stale and must
      // never be submitted as a new summary source.
      final utterances = await _fetchUtterances(dialogId);
      final transcript = _buildFullTranscript(utterances);
      if (transcript.blocks.isEmpty) {
        throw const RepositoryException(
          'A non-empty transcript is required to generate a summary.',
          code: 'EMPTY_TRANSCRIPT',
        );
      }
      final payload = <String, dynamic>{
        'transcript': transcript.text,
        'source_utterance_count': transcript.blocks.length,
      };
      final languages = utterances
          .where((item) => item.text.trim().isNotEmpty)
          .map((item) => item.language?.trim())
          .whereType<String>()
          .where((item) => item.isNotEmpty)
          .toSet();
      if (languages.length == 1) payload['language'] = languages.single;
      final fingerprint = sha256.convert(
        utf8.encode(jsonEncode({'dialog_id': dialogId, 'body': payload})),
      );
      final response = await _dio.post<Map<String, dynamic>>(
        '/v1/dialogs/$dialogId/summary-jobs',
        data: payload,
        options: Options(
          headers: {'Idempotency-Key': 'flutter-summary-v1-$fingerprint'},
        ),
      );
      return DialogSummary.fromJson(response.data!);
    } on DioException catch (error) {
      throw _repositoryError(error);
    }
  }

  @override
  Future<TranscriptionSession> createTranscriptionSession(
    String dialogId, {
    required String kind,
    String? language,
  }) async {
    try {
      final response = await _dio.post<Map<String, dynamic>>(
        '/v1/transcription/sessions',
        data: {
          'dialog_id': dialogId,
          'kind': kind,
          'task_type': 'transcription',
          'language': language,
        },
      );
      return TranscriptionSession.fromJson(response.data!);
    } on DioException catch (error) {
      throw _repositoryError(error);
    }
  }

  @override
  Future<void> uploadAudioChunk({
    required TranscriptionSession session,
    required int sequenceNo,
    required Uint8List bytes,
    required DateTime startedAt,
    required DateTime endedAt,
    required String codec,
    required String contentType,
    required int sampleRate,
    int channels = 1,
    String source = 'self',
    String? deviceName,
  }) async {
    if (!const {'wav', 'flac', 'pcm'}.contains(codec)) {
      throw const FeatureUnavailableException(
        'The current backend accepts WAV, FLAC or PCM chunks only.',
      );
    }
    final digest = sha256.convert(bytes).toString();
    // A retry after a lost response must refer to the same server chunk.
    final chunkId = _uuid.v5(
      Namespace.url.value,
      'pretty-listener/chunk/${session.id}/$sequenceNo/$digest',
    );
    try {
      final preparedResponse = await _dio.post<Map<String, dynamic>>(
        '/v1/transcription/sessions/${session.id}/chunks:prepare',
        data: {
          'id': chunkId,
          'sequence_no': sequenceNo,
          'source': source,
          'device_name': deviceName,
          'audio_started_at': startedAt.toUtc().toIso8601String(),
          'audio_ended_at': endedAt.toUtc().toIso8601String(),
          'codec': codec,
          'content_type': contentType,
          'sample_rate': sampleRate,
          'channels': channels,
          'expected_size_bytes': bytes.length,
        },
      );
      final prepared = PreparedAudioChunk.fromJson(preparedResponse.data!);
      await _uploadDio.putUri<void>(
        Uri.parse(prepared.uploadUrl),
        data: bytes,
        options: Options(
          headers: {
            ...prepared.headers,
            'Content-Length': bytes.length,
            'Content-Type': contentType,
          },
        ),
      );
      await _dio.post<Map<String, dynamic>>(
        '/v1/transcription/sessions/${session.id}/chunks/${prepared.id}:complete-upload',
        data: {'sha256': digest, 'size_bytes': bytes.length},
      );
    } on DioException catch (error) {
      final failure = _repositoryError(error);
      // Prepare validates ID and metadata before reporting an already accepted
      // chunk. The digest-bound ID makes a lost complete response safe to retry.
      if (failure.code == 'CHUNK_UPLOAD_ALREADY_COMPLETED' &&
          error.requestOptions.path.endsWith('/chunks:prepare')) {
        return;
      }
      throw failure;
    }
  }

  @override
  Future<void> finishTranscription(TranscriptionSession session) async {
    try {
      await _dio.post<Map<String, dynamic>>(
        '/v1/transcription/sessions/${session.id}:finish',
      );
    } on DioException catch (error) {
      throw _repositoryError(error);
    }
  }

  static int _utteranceOrder(Utterance a, Utterance b) {
    final time = a.startedAt.compareTo(b.startedAt);
    return time != 0 ? time : a.sequenceNo.compareTo(b.sequenceNo);
  }

  Future<List<Utterance>> _fetchUtterances(
    String dialogId, {
    String? cacheKey,
  }) async {
    final response = await _dio.get<List<dynamic>>(
      '/v1/dialogs/$dialogId/utterances',
    );
    final items = _list(response.data).map(Utterance.fromJson).toList()
      ..sort(_utteranceOrder);
    if (cacheKey != null && !_disposed) {
      await _preferences.setString(
        cacheKey,
        jsonEncode(items.map((item) => item.toJson()).toList()),
      );
    }
    return items;
  }

  static ({String text, List<String> blocks}) _buildFullTranscript(
    Iterable<Utterance> utterances,
  ) {
    final ordered = utterances.toList()..sort(_utteranceOrder);
    final blocks = <String>[];
    for (final utterance in ordered) {
      if (utterance.text.trim().isEmpty) continue;
      final speaker = utterance.speakerId?.trim().isNotEmpty == true
          ? utterance.speakerId!.trim()
          : utterance.source;
      blocks.add(
        '[${utterance.startedAt.toUtc().toIso8601String()} | $speaker]\n'
        '${utterance.text}',
      );
    }
    return (text: blocks.join('\n\n'), blocks: blocks);
  }

  static List<Map<String, dynamic>> _list(Object? value) {
    if (value is! List) return const [];
    return value.map(_map).toList();
  }

  static Map<String, dynamic> _map(Object? value) =>
      Map<String, dynamic>.from(value! as Map);

  static RepositoryException _repositoryError(DioException error) {
    final data = error.response?.data;
    String? code;
    String? message;
    String? requestId;
    Map<String, dynamic> details = const {};
    if (data is Map) {
      final body = Map<String, dynamic>.from(data);
      final detail = body['detail'];
      Map<String, dynamic>? parsedDetail;
      if (detail is Map) {
        parsedDetail = Map<String, dynamic>.from(detail);
      }
      // AppError uses top-level fields. Keep the nested `detail` fallback for
      // older gateways and FastAPI-style wrappers during a rolling upgrade.
      code = _nonEmpty(body['code']) ?? _nonEmpty(parsedDetail?['code']);
      message =
          _nonEmpty(body['message']) ??
          _nonEmpty(parsedDetail?['message']) ??
          (detail is Map ? null : _nonEmpty(detail));
      requestId =
          _nonEmpty(body['request_id']) ??
          _nonEmpty(parsedDetail?['request_id']);
      final rawDetails = body['details'] ?? parsedDetail?['details'];
      if (rawDetails is Map) {
        details = Map<String, dynamic>.unmodifiable(
          Map<String, dynamic>.from(rawDetails),
        );
      }
    }
    requestId ??= _nonEmpty(error.response?.headers.value('x-request-id'));
    return RepositoryException(
      message ?? error.message ?? 'The server request failed.',
      code: code,
      requestId: requestId,
      details: details,
    );
  }

  static String? _nonEmpty(Object? value) {
    final parsed = value?.toString().trim();
    return parsed == null || parsed.isEmpty ? null : parsed;
  }
}

class DemoPrettyListenerRepository implements PrettyListenerRepository {
  DemoPrettyListenerRepository(this._preferences) {
    _restore();
  }

  static const _storeKey = 'pl_demo_repository_v2';
  final SharedPreferences _preferences;
  final Uuid _uuid = const Uuid();
  final List<ConversationDialog> _dialogs = [];
  final List<Utterance> _utterances = [];
  final List<Speaker> _speakers = [];
  final List<DialogSummary> _summaries = [];
  bool _voiceprintConsent = false;

  @override
  bool get isDemo => true;

  void _restore() {
    final stored = _preferences.getString(_storeKey);
    if (stored == null) {
      _seed();
      _persist();
      return;
    }
    try {
      final data = Map<String, dynamic>.from(jsonDecode(stored) as Map);
      _dialogs.addAll(
        (data['dialogs'] as List).map(
          (item) => ConversationDialog.fromJson(_map(item)),
        ),
      );
      _utterances.addAll(
        (data['utterances'] as List).map(
          (item) => Utterance.fromJson(_map(item)),
        ),
      );
      _speakers.addAll(
        (data['speakers'] as List).map((item) => Speaker.fromJson(_map(item))),
      );
      _summaries.addAll(
        (data['summaries'] as List).map(
          (item) => DialogSummary.fromJson(_map(item)),
        ),
      );
      _voiceprintConsent = data['voiceprint_consent'] == true;
    } catch (_) {
      _dialogs.clear();
      _utterances.clear();
      _speakers.clear();
      _summaries.clear();
      _seed();
      _persist();
    }
  }

  void _seed() {
    final now = DateTime.now();
    final productId = _uuid.v4();
    final researchId = _uuid.v4();
    final notesId = _uuid.v4();
    final alexId = _uuid.v4();
    final samId = _uuid.v4();
    _speakers.addAll([
      Speaker(id: alexId, displayName: 'Alex', updatedAt: now),
      Speaker(id: samId, displayName: 'Sam', updatedAt: now),
    ]);
    _dialogs.addAll([
      ConversationDialog(
        id: productId,
        title: 'Product sync',
        startedAt: now.subtract(const Duration(hours: 2)),
        updatedAt: now.subtract(const Duration(hours: 1, minutes: 34)),
      ),
      ConversationDialog(
        id: researchId,
        title: 'Research interview',
        startedAt: now.subtract(const Duration(days: 1, hours: 3)),
        updatedAt: now.subtract(const Duration(days: 1, hours: 2)),
      ),
      ConversationDialog(
        id: notesId,
        title: 'Voice notes',
        startedAt: now.subtract(const Duration(days: 4)),
        updatedAt: now.subtract(const Duration(days: 4)),
      ),
    ]);
    _utterances.addAll([
      _demoUtterance(
        productId,
        alexId,
        0,
        now.subtract(const Duration(hours: 2)),
        'The new import flow is much clearer. We should keep the file requirements visible before upload.',
      ),
      _demoUtterance(
        productId,
        samId,
        1,
        now.subtract(const Duration(hours: 1, minutes: 58)),
        'Agreed. I will also add a processing state so people can safely leave the page and return later.',
      ),
      _demoUtterance(
        productId,
        alexId,
        2,
        now.subtract(const Duration(hours: 1, minutes: 55)),
        'Let us ship both changes with the mobile navigation update on Friday.',
      ),
      _demoUtterance(
        researchId,
        samId,
        0,
        now.subtract(const Duration(days: 1, hours: 3)),
        'I usually record customer calls, but finding a decision later is harder than making the recording.',
      ),
      _demoUtterance(
        researchId,
        alexId,
        1,
        now.subtract(const Duration(days: 1, hours: 2, minutes: 56)),
        'What would make that follow-up easier for you?',
      ),
    ]);
    _summaries.add(
      DialogSummary(
        id: _uuid.v4(),
        dialogId: productId,
        text:
            '## Outcome\n\nThe team approved the updated import flow and processing state.\n\n## Decisions\n\n- Keep file requirements visible before upload.\n- Allow users to leave while processing continues.\n\n## Next steps\n\n- Sam adds the processing state.\n- Release with the mobile navigation update on Friday.',
        model: 'demo-summary',
        modelLabel: 'Pretty Listener preview',
        promptVersion: 'preview-v1',
        sourceUtteranceCount: 3,
        completedAt: now.subtract(const Duration(hours: 1, minutes: 33)),
      ),
    );
  }

  Utterance _demoUtterance(
    String dialogId,
    String speakerId,
    int sequence,
    DateTime startedAt,
    String text,
  ) {
    return Utterance(
      id: _uuid.v4(),
      dialogId: dialogId,
      source: sequence.isEven ? 'self' : 'remote',
      sequenceNo: sequence,
      speakerId: speakerId,
      deviceName: sequence.isEven ? 'This device' : 'Remote microphone',
      startedAt: startedAt,
      endedAt: startedAt.add(const Duration(seconds: 18)),
      text: text,
      durationMs: 18000,
      language: 'en',
    );
  }

  Future<void> _latency([int milliseconds = 180]) =>
      Future<void>.delayed(Duration(milliseconds: milliseconds));

  Future<void> _persist() => _preferences.setString(
    _storeKey,
    jsonEncode({
      'dialogs': _dialogs.map((item) => item.toJson()).toList(),
      'utterances': _utterances.map((item) => item.toJson()).toList(),
      'speakers': _speakers.map((item) => item.toJson()).toList(),
      'summaries': _summaries.map((item) => item.toJson()).toList(),
      'voiceprint_consent': _voiceprintConsent,
    }),
  );

  @override
  Future<List<ConversationDialog>> listDialogs() async {
    await _latency();
    return [..._dialogs]..sort((a, b) => b.startedAt.compareTo(a.startedAt));
  }

  @override
  Future<ConversationDialog> getDialog(String id) async {
    await _latency(80);
    return _dialogs.firstWhere((item) => item.id == id);
  }

  @override
  Future<ConversationDialog> createDialog(
    String title, {
    DateTime? startedAt,
  }) async {
    await _latency();
    final now = startedAt ?? DateTime.now();
    final dialog = ConversationDialog(
      id: _uuid.v4(),
      title: title.trim(),
      startedAt: now,
      updatedAt: now,
    );
    _dialogs.add(dialog);
    await _persist();
    return dialog;
  }

  @override
  Future<ConversationDialog> renameDialog(
    ConversationDialog dialog,
    String title,
  ) async {
    await _latency();
    final index = _dialogs.indexWhere((item) => item.id == dialog.id);
    final updated = dialog.copyWith(
      title: title.trim(),
      updatedAt: DateTime.now(),
      serverVersion: dialog.serverVersion + 1,
    );
    _dialogs[index] = updated;
    await _persist();
    return updated;
  }

  @override
  Future<void> deleteDialog(String id) async {
    await _latency();
    _dialogs.removeWhere((item) => item.id == id);
    _utterances.removeWhere((item) => item.dialogId == id);
    _summaries.removeWhere((item) => item.dialogId == id);
    await _persist();
  }

  @override
  Future<List<Utterance>> listUtterances(String dialogId) async {
    await _latency();
    return _utterances.where((item) => item.dialogId == dialogId).toList()
      ..sort(RestPrettyListenerRepository._utteranceOrder);
  }

  @override
  Future<List<Utterance>> searchUtterances(
    String dialogId,
    String query,
  ) async {
    final items = await listUtterances(dialogId);
    final normalized = query.trim().toLowerCase();
    if (normalized.isEmpty) return items;
    return items
        .where((item) => item.text.toLowerCase().contains(normalized))
        .toList();
  }

  @override
  Future<List<Speaker>> listSpeakers() async {
    await _latency();
    return [..._speakers]
      ..sort((a, b) => a.displayName.compareTo(b.displayName));
  }

  @override
  Future<Speaker> createSpeaker(String name) async {
    await _latency();
    final speaker = Speaker(
      id: _uuid.v4(),
      displayName: name.trim(),
      updatedAt: DateTime.now(),
    );
    _speakers.add(speaker);
    await _persist();
    return speaker;
  }

  @override
  Future<Speaker> renameSpeaker(Speaker speaker, String name) async {
    await _latency();
    final index = _speakers.indexWhere((item) => item.id == speaker.id);
    final updated = speaker.copyWith(
      displayName: name.trim(),
      serverVersion: speaker.serverVersion + 1,
    );
    _speakers[index] = updated;
    await _persist();
    return updated;
  }

  @override
  Future<void> deleteSpeaker(String id) async {
    await _latency();
    _speakers.removeWhere((item) => item.id == id);
    await _persist();
  }

  @override
  Future<Speaker> mergeSpeakers(List<String> sourceIds, String targetId) async {
    await _latency();
    final target = _speakers.firstWhere((item) => item.id == targetId);
    for (var index = 0; index < _utterances.length; index++) {
      final item = _utterances[index];
      if (sourceIds.contains(item.speakerId)) {
        _utterances[index] = Utterance(
          id: item.id,
          dialogId: item.dialogId,
          source: item.source,
          sequenceNo: item.sequenceNo,
          speakerId: targetId,
          deviceName: item.deviceName,
          startedAt: item.startedAt,
          endedAt: item.endedAt,
          text: item.text,
          durationMs: item.durationMs,
          language: item.language,
        );
      }
    }
    _speakers.removeWhere((item) => sourceIds.contains(item.id));
    await _persist();
    return target;
  }

  @override
  Future<bool> getVoiceprintConsent() async {
    await _latency(100);
    return _voiceprintConsent;
  }

  @override
  Future<void> setVoiceprintConsent(bool enabled) async {
    await _latency();
    _voiceprintConsent = enabled;
    await _persist();
  }

  @override
  Future<List<DialogSummary>> listSummaries(String dialogId) async {
    await _latency();
    return _summaries.where((item) => item.dialogId == dialogId).toList()
      ..sort((a, b) => b.completedAt.compareTo(a.completedAt));
  }

  @override
  Future<DialogSummary> generateSummary(String dialogId) async {
    await _latency(900);
    final utterances = _utterances
        .where((item) => item.dialogId == dialogId)
        .toList();
    final highlights = utterances
        .take(3)
        .map((item) => '- ${item.text}')
        .join('\n');
    final summary = DialogSummary(
      id: _uuid.v4(),
      dialogId: dialogId,
      text:
          '## Conversation recap\n\n${utterances.isEmpty ? 'No transcript is available yet.' : highlights}\n\n## Follow-up\n\nReview the transcript and assign the next actions.',
      model: 'demo-summary',
      modelLabel: 'Pretty Listener preview',
      promptVersion: 'preview-v1',
      sourceUtteranceCount: utterances.length,
      completedAt: DateTime.now(),
    );
    _summaries.add(summary);
    await _persist();
    return summary;
  }

  @override
  Future<TranscriptionSession> createTranscriptionSession(
    String dialogId, {
    required String kind,
    String? language,
  }) async {
    await _latency();
    return TranscriptionSession(
      id: _uuid.v4(),
      dialogId: dialogId,
      kind: kind,
      state: 'uploading',
      createdAt: DateTime.now(),
    );
  }

  @override
  Future<void> uploadAudioChunk({
    required TranscriptionSession session,
    required int sequenceNo,
    required Uint8List bytes,
    required DateTime startedAt,
    required DateTime endedAt,
    required String codec,
    required String contentType,
    required int sampleRate,
    int channels = 1,
    String source = 'self',
    String? deviceName,
  }) async {
    await _latency(320);
    const phrases = [
      'The recording is connected and the transcript is arriving from the backend.',
      'Important decisions stay attached to the moment they were discussed.',
      'We can rename speakers and export the result when the conversation is complete.',
    ];
    _utterances.add(
      Utterance(
        id: _uuid.v4(),
        dialogId: session.dialogId,
        source: source,
        sequenceNo: sequenceNo,
        speakerId: _speakers[sequenceNo % _speakers.length].id,
        deviceName: deviceName ?? 'This device',
        startedAt: startedAt,
        endedAt: endedAt,
        text: phrases[sequenceNo % phrases.length],
        durationMs: endedAt.difference(startedAt).inMilliseconds,
        language: 'en',
      ),
    );
    await _persist();
  }

  @override
  Future<void> finishTranscription(TranscriptionSession session) async {
    await _latency(400);
    final index = _dialogs.indexWhere((item) => item.id == session.dialogId);
    if (index >= 0) {
      _dialogs[index] = _dialogs[index].copyWith(updatedAt: DateTime.now());
    }
    await _persist();
  }

  static Map<String, dynamic> _map(Object? value) =>
      Map<String, dynamic>.from(value! as Map);
}
