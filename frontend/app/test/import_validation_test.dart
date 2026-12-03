import 'dart:typed_data';

import 'package:file_selector_platform_interface/file_selector_platform_interface.dart';
import 'package:flutter/material.dart';
import 'package:flutter_localizations/flutter_localizations.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pretty_listener/data/pretty_listener_repository.dart';
import 'package:pretty_listener/l10n/generated/app_localizations.dart';
import 'package:pretty_listener/models/models.dart';
import 'package:pretty_listener/screens/import_screen.dart';
import 'package:pretty_listener/state/app_state.dart';

class _LargeFile extends XFile {
  _LargeFile() : super('/large.wav');
  bool read = false;
  @override
  String get name => 'large.wav';
  @override
  Future<int> length() async => maxCloudImportBytes + 1;
  @override
  Future<Uint8List> readAsBytes() async {
    read = true;
    throw StateError('Must not load oversized file');
  }
}

class _Picker extends FileSelectorPlatform {
  _Picker(this.file);
  final XFile file;
  @override
  Future<XFile?> openFile({
    List<XTypeGroup>? acceptedTypeGroups,
    String? initialDirectory,
    String? confirmButtonText,
  }) async => file;
}

class _Repository implements PrettyListenerRepository {
  int created = 0;
  @override
  bool get isDemo => false;
  @override
  Future<ConversationDialog> createDialog(
    String title, {
    DateTime? startedAt,
  }) async {
    created++;
    throw StateError('Must not create a dialog');
  }

  @override
  dynamic noSuchMethod(Invocation invocation) => super.noSuchMethod(invocation);
}

void main() {
  testWidgets(
    'oversized import is rejected before reading audio or creating server data',
    (tester) async {
      tester.view.physicalSize = const Size(1280, 1024);
      tester.view.devicePixelRatio = 1;
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);
      final original = FileSelectorPlatform.instance;
      final file = _LargeFile();
      FileSelectorPlatform.instance = _Picker(file);
      addTearDown(() => FileSelectorPlatform.instance = original);
      final repository = _Repository();
      await tester.pumpWidget(
        ProviderScope(
          overrides: [repositoryProvider.overrideWithValue(repository)],
          child: MaterialApp(
            locale: const Locale('en'),
            supportedLocales: AppLocalizations.supportedLocales,
            localizationsDelegates: const [
              AppLocalizations.delegate,
              GlobalMaterialLocalizations.delegate,
              GlobalWidgetsLocalizations.delegate,
              GlobalCupertinoLocalizations.delegate,
            ],
            home: const Scaffold(body: ImportScreen()),
          ),
        ),
      );
      await tester.tap(find.byType(OutlinedButton));
      await tester.pumpAndSettle();
      await tester.tap(find.byType(FilledButton));
      await tester.pumpAndSettle();
      expect(file.read, isFalse);
      expect(repository.created, 0);
      expect(find.textContaining('exceeds the 25 MiB'), findsOneWidget);
    },
  );
}
