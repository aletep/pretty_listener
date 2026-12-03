import 'dart:async';
import 'dart:convert';
import 'dart:typed_data';

import 'package:dio/dio.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pretty_listener/core/app_config.dart';
import 'package:pretty_listener/data/pretty_listener_repository.dart';
import 'package:pretty_listener/models/models.dart';
import 'package:shared_preferences/shared_preferences.dart';

const _config = AppConfig(
  apiBaseUrl: 'https://api.example.test',
  issuerUrl: 'https://id.example.test',
  webClientId: 'web',
  mobileClientId: 'mobile',
  demoMode: false,
  devUser: '',
  allowInsecureLocalHttp: false,
);

class _Adapter implements HttpClientAdapter {
  _Adapter(this.handle);
  final FutureOr<ResponseBody> Function(RequestOptions) handle;
  @override
  Future<ResponseBody> fetch(
    RequestOptions options,
    Stream<Uint8List>? stream,
    Future<void>? cancel,
  ) async => await handle(options);
  @override
  void close({bool force = false}) {}
}

ResponseBody _json(Object value, [int status = 200]) => ResponseBody.fromString(
  jsonEncode(value),
  status,
  headers: {
    Headers.contentTypeHeader: [Headers.jsonContentType],
  },
);
void main() {
  test(
    'audio retries reuse identity after PUT failure and lost completion response',
    () async {
      SharedPreferences.setMockInitialValues({});
      final preferences = await SharedPreferences.getInstance();
      final preparedIds = <String>[];
      var uploads = 0;
      var completions = 0;
      var accepted = false;
      final api = Dio(BaseOptions(baseUrl: _config.apiBaseUrl))
        ..httpClientAdapter = _Adapter((options) {
          if (options.path.endsWith('/chunks:prepare')) {
            final id = (options.data as Map)['id'] as String;
            preparedIds.add(id);
            if (preparedIds.first != id) {
              return _json({'code': 'CHUNK_SEQUENCE_CONFLICT'}, 409);
            }
            if (accepted) {
              return _json({'code': 'CHUNK_UPLOAD_ALREADY_COMPLETED'}, 409);
            }
            return _json({
              'chunk': {'id': id},
              'upload_url': 'https://storage.example.test/audio',
              'headers': {},
            });
          }
          completions++;
          accepted = true;
          return _json({'code': 'RESPONSE_LOST'}, 503);
        });
      final storage = Dio()
        ..httpClientAdapter = _Adapter((options) {
          uploads++;
          return _json({}, uploads == 1 ? 503 : 200);
        });
      final repository = RestPrettyListenerRepository(
        _config,
        preferences,
        () async => 'token',
        dio: api,
        uploadDio: storage,
      );
      addTearDown(repository.dispose);
      final session = TranscriptionSession(
        id: 'session',
        dialogId: 'dialog',
        kind: 'live',
        state: 'accepting',
        createdAt: DateTime(2026),
      );
      Future<void> upload([List<int> bytes = const [1, 2]]) =>
          repository.uploadAudioChunk(
            session: session,
            sequenceNo: 0,
            bytes: Uint8List.fromList(bytes),
            startedAt: DateTime(2026),
            endedAt: DateTime(2026, 1, 1, 0, 0, 5),
            codec: 'pcm',
            contentType: 'audio/L16',
            sampleRate: 16000,
          );
      await expectLater(upload(), throwsA(isA<RepositoryException>()));
      await expectLater(upload(), throwsA(isA<RepositoryException>()));
      await upload();
      expect(preparedIds.toSet(), hasLength(1));
      expect(uploads, 2);
      expect(completions, 1);
      await expectLater(
        upload([3, 4]),
        throwsA(
          isA<RepositoryException>().having(
            (e) => e.code,
            'code',
            'CHUNK_SEQUENCE_CONFLICT',
          ),
        ),
      );
    },
  );
  test('disposed account cannot repopulate persisted read caches', () async {
    SharedPreferences.setMockInitialValues({});
    final preferences = await SharedPreferences.getInstance();
    final response = Completer<ResponseBody>();
    final requested = Completer<void>();
    final dio = Dio(BaseOptions(baseUrl: _config.apiBaseUrl))
      ..httpClientAdapter = _Adapter((_) {
        requested.complete();
        return response.future;
      });
    final repository = RestPrettyListenerRepository(
      _config,
      preferences,
      () async => 'token',
      dio: dio,
    );
    final pending = repository.listDialogs();
    await requested.future;
    repository.dispose();
    response.complete(
      _json([
        {
          'id': 'alice-dialog',
          'title': 'Private',
          'started_at': '2026-01-01T00:00:00Z',
        },
      ]),
    );
    await pending;
    expect(preferences.getString('pl_cache_dialogs_v1'), isNull);
  });
}
