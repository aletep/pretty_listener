import 'dart:collection';

/// Keeps audio until the server acknowledges it. A failed upload stays at the
/// head, so retrying preserves both ordering and all subsequent chunks.
class AudioUploadQueue {
  final Queue<Future<void> Function()> _pending = Queue();
  Future<void>? _draining;

  int get length => _pending.length;

  void add(Future<void> Function() upload) => _pending.add(upload);

  Future<void> drain() {
    return _draining ??= _drain().whenComplete(() => _draining = null);
  }

  Future<void> _drain() async {
    while (_pending.isNotEmpty) {
      await _pending.first();
      _pending.removeFirst();
    }
  }
}
