import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:pretty_listener/data/pretty_listener_repository.dart';
import 'package:shared_preferences/shared_preferences.dart';

void main() {
  late DemoPrettyListenerRepository repository;

  setUp(() async {
    SharedPreferences.setMockInitialValues({});
    repository = DemoPrettyListenerRepository(
      await SharedPreferences.getInstance(),
    );
  });

  test('demo repository supports the dialog lifecycle', () async {
    final seeded = await repository.listDialogs();
    expect(seeded, isNotEmpty);

    final created = await repository.createDialog('Planning call');
    expect(
      (await repository.listDialogs()).map((item) => item.id),
      contains(created.id),
    );

    final renamed = await repository.renameDialog(created, 'Weekly planning');
    expect(renamed.title, 'Weekly planning');
    expect(renamed.serverVersion, created.serverVersion + 1);

    await repository.deleteDialog(created.id);
    expect(
      (await repository.listDialogs()).map((item) => item.id),
      isNot(contains(created.id)),
    );
  });

  test('audio chunks become transcript items in preview mode', () async {
    final dialog = await repository.createDialog('Recorded dialog');
    final session = await repository.createTranscriptionSession(
      dialog.id,
      kind: 'live',
    );
    final started = DateTime.now();

    await repository.uploadAudioChunk(
      session: session,
      sequenceNo: 0,
      bytes: Uint8List.fromList(List.filled(3200, 1)),
      startedAt: started,
      endedAt: started.add(const Duration(milliseconds: 100)),
      codec: 'pcm',
      contentType: 'audio/L16',
      sampleRate: 16000,
    );
    await repository.finishTranscription(session);

    final utterances = await repository.listUtterances(dialog.id);
    expect(utterances, hasLength(1));
    expect(utterances.single.text, isNotEmpty);
  });

  test('voiceprint consent is explicit and reversible', () async {
    expect(await repository.getVoiceprintConsent(), isFalse);
    await repository.setVoiceprintConsent(true);
    expect(await repository.getVoiceprintConsent(), isTrue);
    await repository.setVoiceprintConsent(false);
    expect(await repository.getVoiceprintConsent(), isFalse);
  });
}
