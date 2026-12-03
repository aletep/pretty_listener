import 'dart:async';

import 'package:flutter_test/flutter_test.dart';
import 'package:pretty_listener/data/audio_upload_queue.dart';

void main() {
  test(
    'failed audio and following chunks survive and retry in order',
    () async {
      final queue = AudioUploadQueue();
      final sent = <int>[];
      var offline = true;
      queue.add(() async {
        sent.add(0);
        if (offline) throw StateError('offline');
      });
      queue.add(() async => sent.add(1));
      await expectLater(queue.drain(), throwsStateError);
      expect(queue.length, 2);
      expect(sent, [0]);

      offline = false;
      await queue.drain();
      expect(sent, [0, 0, 1]);
      expect(queue.length, 0);

      queue.add(() async => sent.add(2));
      await queue.drain();
      expect(sent, [0, 0, 1, 2]);
      expect(queue.length, 0);
    },
  );

  test('concurrent drains do not upload a pending chunk twice', () async {
    final queue = AudioUploadQueue();
    final uploaded = Completer<void>();
    var attempts = 0;
    queue.add(() {
      attempts++;
      return uploaded.future;
    });
    final first = queue.drain();
    final second = queue.drain();
    uploaded.complete();
    await Future.wait([first, second]);
    expect(attempts, 1);
    expect(queue.length, 0);
  });
}
