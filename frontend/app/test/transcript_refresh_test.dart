import 'package:flutter/material.dart';
import 'package:flutter_localizations/flutter_localizations.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pretty_listener/data/pretty_listener_repository.dart';
import 'package:pretty_listener/l10n/generated/app_localizations.dart';
import 'package:pretty_listener/models/models.dart';
import 'package:pretty_listener/screens/dialog_detail_screen.dart';
import 'package:pretty_listener/state/app_state.dart';

class _Repository implements PrettyListenerRepository {
  int reads = 0;
  List<Utterance> utterances = [];
  @override
  Future<ConversationDialog> getDialog(String id) async => ConversationDialog(
    id: id,
    title: 'Imported audio',
    startedAt: DateTime(2026),
    updatedAt: DateTime(2026),
  );
  @override
  Future<List<Utterance>> listUtterances(String id) async {
    reads++;
    return utterances;
  }

  @override
  Future<List<Speaker>> listSpeakers() async => [];
  @override
  dynamic noSuchMethod(Invocation invocation) => super.noSuchMethod(invocation);
}

void main() {
  testWidgets(
    'empty transcript updates when worker finishes and stops polling on exit',
    (tester) async {
      tester.view.physicalSize = const Size(1280, 1024);
      tester.view.devicePixelRatio = 1;
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);
      final repository = _Repository();
      await tester.pumpWidget(
        ProviderScope(
          overrides: [
            repositoryProvider.overrideWithValue(repository),
            authIdentityProvider.overrideWithValue('Alice'),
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
            home: const Scaffold(
              body: DialogDetailScreen(dialogId: 'd1', tab: 'transcript'),
            ),
          ),
        ),
      );
      await tester.pumpAndSettle();
      expect(find.byType(RefreshIndicator), findsOneWidget);
      repository.utterances = [
        Utterance(
          id: 'u1',
          dialogId: 'd1',
          source: 'self',
          sequenceNo: 0,
          startedAt: DateTime(2026),
          endedAt: DateTime(2026),
          text: 'Worker finished transcript',
          durationMs: 1000,
        ),
      ];
      await tester.pump(const Duration(seconds: 5));
      await tester.pumpAndSettle();
      expect(find.text('Worker finished transcript'), findsOneWidget);
      expect(repository.reads, 2);
      await tester.pumpWidget(const SizedBox());
      await tester.pump(const Duration(seconds: 20));
      expect(repository.reads, 2);
    },
  );
}
