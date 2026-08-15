import 'dart:async';
import 'dart:convert';
import 'dart:typed_data';

import 'package:dio/dio.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pretty_listener/core/app_config.dart';
import 'package:pretty_listener/data/pretty_listener_repository.dart';
import 'package:pretty_listener/models/models.dart';
import 'package:shared_preferences/shared_preferences.dart';

void main() {
  late _RecordingAdapter adapter;
  late RestPrettyListenerRepository repository;

  setUp(() async {
    SharedPreferences.setMockInitialValues({});
    adapter = _RecordingAdapter();
    final dio = Dio(BaseOptions(baseUrl: 'https://api.example.test'))
      ..httpClientAdapter = adapter;
    repository = RestPrettyListenerRepository(
      const AppConfig(
        apiBaseUrl: 'https://api.example.test',
        issuerUrl: 'https://id.example.test/realms/app',
        webClientId: 'web',
        mobileClientId: 'mobile',
        demoMode: false,
        devUser: '',
        allowInsecureLocalHttp: false,
      ),
      await SharedPreferences.getInstance(),
      () async => 'access-token',
      dio: dio,
    );
  });

  test('generateSummary sends the complete ordered transcript once', () async {
    adapter.utterances = [
      _utterance(
        id: 'second',
        sequence: 2,
        startedAt: '2026-08-12T12:00:02Z',
        source: 'remote',
        speakerId: 'speaker-bob',
        text: 'Second exact line with a final decision.',
      ),
      _utterance(
        id: 'blank',
        sequence: 1,
        startedAt: '2026-08-12T12:00:01Z',
        source: 'remote',
        text: '   ',
      ),
      _utterance(
        id: 'first',
        sequence: 0,
        startedAt: '2026-08-12T12:00:00Z',
        source: 'self',
        text: 'First exact line.\nIt keeps its embedded newline.',
      ),
    ];

    final summary = await repository.generateSummary('dialog-1');

    expect(summary.id, 'summary-1');
    final request = adapter.summaryRequests.single;
    expect(request.path, '/v1/dialogs/dialog-1/summary-jobs');
    expect(request.headers['Authorization'], 'Bearer access-token');
    expect(request.data['source_utterance_count'], 2);
    expect(request.data['language'], 'en');
    expect(
      request.data['transcript'],
      '[2026-08-12T12:00:00.000Z | self]\n'
      'First exact line.\nIt keeps its embedded newline.\n\n'
      '[2026-08-12T12:00:02.000Z | speaker-bob]\n'
      'Second exact line with a final decision.',
    );
    expect(
      request.headers['Idempotency-Key'],
      matches(RegExp(r'^flutter-summary-v1-[0-9a-f]{64}$')),
    );
  });

  test(
    'summary retries reuse an idempotency key bound to the full body',
    () async {
      adapter.utterances = [
        _utterance(
          id: 'only',
          sequence: 0,
          startedAt: '2026-08-12T12:00:00Z',
          source: 'self',
          text: 'Stable transcript.',
        ),
      ];

      await repository.generateSummary('dialog-1');
      await repository.generateSummary('dialog-1');

      expect(adapter.summaryRequests, hasLength(2));
      expect(
        adapter.summaryRequests[0].headers['Idempotency-Key'],
        adapter.summaryRequests[1].headers['Idempotency-Key'],
      );
      expect(adapter.summaryRequests[0].data, adapter.summaryRequests[1].data);
    },
  );

  test('summary payload does not truncate a long transcript', () async {
    final longText = 'BEGIN-${List.filled(100000, 'x').join()}-END';
    adapter.utterances = [
      _utterance(
        id: 'long',
        sequence: 0,
        startedAt: '2026-08-12T12:00:00Z',
        source: 'self',
        text: longText,
      ),
    ];

    await repository.generateSummary('dialog-1');

    final transcript =
        adapter.summaryRequests.single.data['transcript'] as String;
    expect(transcript, endsWith(longText));
    expect(transcript, contains('-END'));
    expect(transcript.length, greaterThan(100000));
  });

  test(
    'summary idempotency key changes with the complete transcript',
    () async {
      adapter.utterances = [
        _utterance(
          id: 'only',
          sequence: 0,
          startedAt: '2026-08-12T12:00:00Z',
          source: 'self',
          text: 'First revision.',
        ),
      ];
      await repository.generateSummary('dialog-1');
      final firstKey =
          adapter.summaryRequests.single.headers['Idempotency-Key'];
      adapter.utterances = [
        _utterance(
          id: 'only',
          sequence: 0,
          startedAt: '2026-08-12T12:00:00Z',
          source: 'self',
          text: 'Second revision changes the full body.',
        ),
      ];

      await repository.generateSummary('dialog-1');

      expect(
        adapter.summaryRequests.last.headers['Idempotency-Key'],
        isNot(firstKey),
      );
    },
  );

  test(
    'an empty transcript is rejected before creating a summary job',
    () async {
      adapter.utterances = [
        _utterance(
          id: 'blank',
          sequence: 0,
          startedAt: '2026-08-12T12:00:00Z',
          source: 'self',
          text: '\n ',
        ),
      ];

      await expectLater(
        repository.generateSummary('dialog-1'),
        throwsA(
          isA<RepositoryException>().having(
            (error) => error.code,
            'code',
            'EMPTY_TRANSCRIPT',
          ),
        ),
      );
      expect(adapter.summaryRequests, isEmpty);
    },
  );

  test('summary creation never submits a stale cached transcript', () async {
    adapter.utterances = [
      _utterance(
        id: 'cached',
        sequence: 0,
        startedAt: '2026-08-12T12:00:00Z',
        source: 'self',
        text: 'Previously cached text.',
      ),
    ];
    await repository.listUtterances('dialog-1');
    adapter.failUtteranceReads = true;

    await expectLater(
      repository.generateSummary('dialog-1'),
      throwsA(isA<RepositoryException>()),
    );
    expect(adapter.summaryRequests, isEmpty);
  });

  test('top-level backend quota error preserves code and request ID', () async {
    adapter.utterances = [
      _utterance(
        id: 'only',
        sequence: 0,
        startedAt: '2026-08-12T12:00:00Z',
        source: 'self',
        text: 'A complete transcript.',
      ),
    ];
    adapter.summaryError = {
      'code': 'MONTHLY_SUMMARY_TOKEN_QUOTA_EXCEEDED',
      'message': 'The monthly summary token quota is exhausted',
      'details': {'fallback': 'local'},
      'request_id': 'request-quota-1',
    };

    await expectLater(
      repository.generateSummary('dialog-1'),
      throwsA(
        isA<RepositoryException>()
            .having(
              (error) => error.code,
              'code',
              'MONTHLY_SUMMARY_TOKEN_QUOTA_EXCEEDED',
            )
            .having(
              (error) => error.message,
              'message',
              'The monthly summary token quota is exhausted',
            )
            .having((error) => error.requestId, 'requestId', 'request-quota-1')
            .having((error) => error.details['fallback'], 'fallback', 'local'),
      ),
    );
  });

  test('top-level backend auth error is parsed on transcript fetch', () async {
    adapter.utteranceError = {
      'code': 'AUTHENTICATION_REQUIRED',
      'message': 'Authentication is required',
      'details': <String, dynamic>{},
      'request_id': 'request-auth-1',
    };

    await expectLater(
      repository.generateSummary('dialog-1'),
      throwsA(
        isA<RepositoryException>()
            .having((error) => error.code, 'code', 'AUTHENTICATION_REQUIRED')
            .having((error) => error.requestId, 'requestId', 'request-auth-1'),
      ),
    );
    expect(adapter.summaryRequests, isEmpty);
  });

  test('legacy nested detail error remains supported', () async {
    adapter.utteranceError = {
      'detail': {
        'code': 'LEGACY_PROVIDER_UNAVAILABLE',
        'message': 'The provider is temporarily unavailable',
        'request_id': 'request-legacy-1',
        'details': {'retryable': true},
      },
    };

    await expectLater(
      repository.generateSummary('dialog-1'),
      throwsA(
        isA<RepositoryException>()
            .having(
              (error) => error.code,
              'code',
              'LEGACY_PROVIDER_UNAVAILABLE',
            )
            .having((error) => error.requestId, 'requestId', 'request-legacy-1')
            .having((error) => error.details['retryable'], 'retryable', true),
      ),
    );
  });
}

Map<String, dynamic> _utterance({
  required String id,
  required int sequence,
  required String startedAt,
  required String source,
  required String text,
  String? speakerId,
}) => {
  'id': id,
  'dialog_id': 'dialog-1',
  'source': source,
  'sequence_no': sequence,
  'speaker_id': speakerId,
  'started_at': startedAt,
  'ended_at': startedAt,
  'language': 'en',
  'text': text,
  'duration_ms': 500,
};

class _CapturedRequest {
  const _CapturedRequest(this.path, this.data, this.headers);

  final String path;
  final Map<String, dynamic> data;
  final Map<String, dynamic> headers;
}

class _RecordingAdapter implements HttpClientAdapter {
  List<Map<String, dynamic>> utterances = [];
  bool failUtteranceReads = false;
  Map<String, dynamic>? utteranceError;
  Map<String, dynamic>? summaryError;
  final List<_CapturedRequest> summaryRequests = [];

  @override
  Future<ResponseBody> fetch(
    RequestOptions options,
    Stream<Uint8List>? requestStream,
    Future<void>? cancelFuture,
  ) async {
    if (options.method == 'GET' &&
        options.path == '/v1/dialogs/dialog-1/utterances') {
      if (failUtteranceReads || utteranceError != null) {
        return _json(
          utteranceError ?? {'detail': 'temporarily unavailable'},
          statusCode: utteranceError == null ? 503 : 401,
        );
      }
      return _json(utterances);
    }
    if (options.method == 'POST' &&
        options.path == '/v1/dialogs/dialog-1/summary-jobs') {
      if (summaryError != null) {
        return _json(summaryError!, statusCode: 402);
      }
      summaryRequests.add(
        _CapturedRequest(
          options.path,
          Map<String, dynamic>.from(options.data as Map),
          Map<String, dynamic>.from(options.headers),
        ),
      );
      return _json({
        'id': 'summary-1',
        'dialog_id': 'dialog-1',
        'text': 'Generated summary',
        'model': 'summary-model',
        'model_label': 'Pretty Listener Cloud',
        'prompt_version': 'full-transcript-v1',
        'source_utterance_count': 2,
        'completed_at': '2026-08-12T12:01:00Z',
      }, statusCode: summaryRequests.length == 1 ? 201 : 200);
    }
    return _json({'detail': 'not found'}, statusCode: 404);
  }

  ResponseBody _json(Object value, {int statusCode = 200}) =>
      ResponseBody.fromString(
        jsonEncode(value),
        statusCode,
        headers: {
          Headers.contentTypeHeader: [Headers.jsonContentType],
        },
      );

  @override
  void close({bool force = false}) {}
}
