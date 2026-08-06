import 'dart:typed_data';

class AudioMetadata {
  const AudioMetadata({
    required this.sampleRate,
    required this.channels,
    required this.duration,
  });

  final int sampleRate;
  final int channels;
  final Duration duration;

  static AudioMetadata parse(String extension, Uint8List bytes) {
    if (extension == 'wav') return _wav(bytes);
    if (extension == 'flac') return _flac(bytes);
    return fallback;
  }

  static AudioMetadata _wav(Uint8List bytes) {
    if (bytes.length < 44 ||
        _ascii(bytes, 0, 4) != 'RIFF' ||
        _ascii(bytes, 8, 4) != 'WAVE') {
      return fallback;
    }
    final data = ByteData.sublistView(bytes);
    var offset = 12;
    var sampleRate = 16000;
    var channels = 1;
    var bitsPerSample = 16;
    var dataSize = 0;
    while (offset + 8 <= bytes.length) {
      final id = _ascii(bytes, offset, 4);
      final size = data.getUint32(offset + 4, Endian.little);
      final body = offset + 8;
      if (body + size > bytes.length) break;
      if (id == 'fmt ' && size >= 16) {
        channels = data.getUint16(body + 2, Endian.little);
        sampleRate = data.getUint32(body + 4, Endian.little);
        bitsPerSample = data.getUint16(body + 14, Endian.little);
      } else if (id == 'data') {
        dataSize = size;
      }
      offset = body + size + (size.isOdd ? 1 : 0);
    }
    if (sampleRate < 8000 ||
        sampleRate > 192000 ||
        channels < 1 ||
        channels > 2) {
      return fallback;
    }
    final bytesPerSecond = sampleRate * channels * (bitsPerSample / 8);
    final microseconds = bytesPerSecond <= 0
        ? Duration.microsecondsPerSecond
        : (dataSize / bytesPerSecond * Duration.microsecondsPerSecond).round();
    return AudioMetadata(
      sampleRate: sampleRate,
      channels: channels,
      duration: Duration(
        microseconds: microseconds.clamp(1, 86400000000).toInt(),
      ),
    );
  }

  static AudioMetadata _flac(Uint8List bytes) {
    if (bytes.length < 42 || _ascii(bytes, 0, 4) != 'fLaC') return fallback;
    var offset = 4;
    while (offset + 4 <= bytes.length) {
      final header = bytes[offset];
      final type = header & 0x7f;
      final size =
          (bytes[offset + 1] << 16) |
          (bytes[offset + 2] << 8) |
          bytes[offset + 3];
      final body = offset + 4;
      if (body + size > bytes.length) break;
      if (type == 0 && size >= 34) {
        final sampleRate =
            (bytes[body + 10] << 12) |
            (bytes[body + 11] << 4) |
            (bytes[body + 12] >> 4);
        final channels = ((bytes[body + 12] & 0x0e) >> 1) + 1;
        final totalSamples =
            ((bytes[body + 13] & 0x0f) << 32) |
            (bytes[body + 14] << 24) |
            (bytes[body + 15] << 16) |
            (bytes[body + 16] << 8) |
            bytes[body + 17];
        if (sampleRate < 8000 || sampleRate > 192000 || channels > 2) {
          return fallback;
        }
        final microseconds = totalSamples == 0
            ? Duration.microsecondsPerSecond
            : (totalSamples / sampleRate * Duration.microsecondsPerSecond)
                  .round();
        return AudioMetadata(
          sampleRate: sampleRate,
          channels: channels,
          duration: Duration(
            microseconds: microseconds.clamp(1, 86400000000).toInt(),
          ),
        );
      }
      offset = body + size;
      if ((header & 0x80) != 0) break;
    }
    return fallback;
  }

  static String _ascii(Uint8List bytes, int start, int length) {
    if (start + length > bytes.length) return '';
    return String.fromCharCodes(bytes.sublist(start, start + length));
  }

  static const fallback = AudioMetadata(
    sampleRate: 16000,
    channels: 1,
    duration: Duration(seconds: 1),
  );
}
