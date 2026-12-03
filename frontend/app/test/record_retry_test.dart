import 'dart:async';
import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:flutter_localizations/flutter_localizations.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pretty_listener/data/pretty_listener_repository.dart';
import 'package:pretty_listener/l10n/generated/app_localizations.dart';
import 'package:pretty_listener/models/models.dart';
import 'package:pretty_listener/screens/record_screen.dart';
import 'package:pretty_listener/state/app_state.dart';
import 'package:record/record.dart';
import 'package:shared_preferences/shared_preferences.dart';

class _Recorder extends RecordPlatform {
  @override
  Future<void> create(String id) async {}
  StreamController<Uint8List>? audio;
  @override
  Future<bool> hasPermission(String id, {bool request = true}) async => true;
  @override
  Future<Stream<Uint8List>> startStream(String id, RecordConfig config) async {
    audio = StreamController<Uint8List>();
    return audio!.stream;
  }

  @override
  Future<String?> stop(String id) async {
    return null;
  }

  @override
  Future<void> dispose(String id) async {
    unawaited(audio?.close());
  }

  @override
  Stream<RecordState> onStateChanged(String id) => const Stream.empty();
  @override
  dynamic noSuchMethod(Invocation invocation) => super.noSuchMethod(invocation);
}

class _Repository implements PrettyListenerRepository {
  bool offline = true;
  int created = 0;
  int finished = 0;
  final sent = <String>[];
  @override
  Future<TranscriptionSession> createTranscriptionSession(
    String dialogId, {
    required String kind,
    String? language,
  }) async {
    created++;
    return TranscriptionSession(
      id: 'session-$created',
      dialogId: dialogId,
      kind: kind,
      state: 'accepting',
      createdAt: DateTime(2026),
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
    if (offline) throw StateError('offline');
    sent.add('${session.id}:$sequenceNo:${bytes.first}');
  }

  @override
  Future<void> finishTranscription(TranscriptionSession session) async {
    finished++;
  }

  @override
  dynamic noSuchMethod(Invocation invocation) => super.noSuchMethod(invocation);
}

void main() {
  testWidgets(
    'failed chunks can be retried before recording again in a new session',
    (tester) async {
      tester.view.physicalSize = const Size(1280, 1024);
      tester.view.devicePixelRatio = 1;
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);
      SharedPreferences.setMockInitialValues({});
      final preferences = await SharedPreferences.getInstance();
      final original = RecordPlatform.instance;
      final recorder = _Recorder();
      RecordPlatform.instance = recorder;
      addTearDown(() => RecordPlatform.instance = original);
      final repository = _Repository();
      await tester.pumpWidget(
        ProviderScope(
          overrides: [
            repositoryProvider.overrideWithValue(repository),
            sharedPreferencesProvider.overrideWithValue(preferences),
            authIdentityProvider.overrideWithValue('user'),
          ],
          child: MaterialApp(
            locale: const Locale('en'),
            supportedLocales: AppLocalizations.supportedLocales,
            localizationsDelegates: const [
              AppLocalizations.delegate,
              GlobalMaterialLocalizations.delegate,
              GlobalWidgetsLocalizations.delegate,
              GlobalCupertinoLocalizations.delegate,
            ],
            home: const Scaffold(body: RecordScreen(initialDialogId: 'dialog')),
          ),
        ),
      );
      await tester.pumpAndSettle();
      await tester.tap(find.byIcon(Icons.mic_rounded));
      await tester.pumpAndSettle();
      recorder.audio!.add(Uint8List(160000)..[0] = 1);
      await tester.pumpAndSettle();
      expect(find.textContaining('offline'), findsOneWidget);
      recorder.audio!.add(Uint8List(160000)..[0] = 2);
      await tester.pumpAndSettle();
      await tester.tap(find.byIcon(Icons.stop_rounded));
      // Stream cancellation crosses the binding's fake/real async boundary.
      for (var step = 0; step < 5; step++) {
        await tester.pump();
        await tester.runAsync(() => Future<void>.delayed(Duration.zero));
      }
      await tester.pumpAndSettle();
      expect(repository.finished, 0);
      expect(find.text('Retry'), findsOneWidget);
      repository.offline = false;
      await tester.tap(find.text('Retry'));
      await tester.pumpAndSettle();
      expect(repository.sent, ['session-1:0:1', 'session-1:1:2']);
      expect(repository.finished, 1);
      await tester.tap(find.byIcon(Icons.mic_rounded));
      await tester.pumpAndSettle();
      recorder.audio!.add(Uint8List(160000)..[0] = 3);
      await tester.pumpAndSettle();
      await tester.tap(find.byIcon(Icons.stop_rounded));
      // Stream cancellation crosses the binding's fake/real async boundary.
      for (var step = 0; step < 5; step++) {
        await tester.pump();
        await tester.runAsync(() => Future<void>.delayed(Duration.zero));
      }
      await tester.pumpAndSettle();
      expect(repository.sent.last, 'session-2:0:3');
      expect(repository.finished, 2);
      await tester.pumpWidget(const SizedBox());
      await tester.pumpAndSettle();
    },
  );
}
