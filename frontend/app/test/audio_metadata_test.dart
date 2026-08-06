import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:pretty_listener/core/audio_metadata.dart';

void main() {
  test('reads sample rate, channels, and duration from WAV', () {
    const sampleRate = 48000;
    const channels = 2;
    const dataSize = sampleRate * channels * 2;
    final bytes = Uint8List(44 + dataSize);
    final data = ByteData.sublistView(bytes);

    _writeAscii(bytes, 0, 'RIFF');
    data.setUint32(4, 36 + dataSize, Endian.little);
    _writeAscii(bytes, 8, 'WAVE');
    _writeAscii(bytes, 12, 'fmt ');
    data.setUint32(16, 16, Endian.little);
    data.setUint16(20, 1, Endian.little);
    data.setUint16(22, channels, Endian.little);
    data.setUint32(24, sampleRate, Endian.little);
    data.setUint32(28, sampleRate * channels * 2, Endian.little);
    data.setUint16(32, channels * 2, Endian.little);
    data.setUint16(34, 16, Endian.little);
    _writeAscii(bytes, 36, 'data');
    data.setUint32(40, dataSize, Endian.little);

    final metadata = AudioMetadata.parse('wav', bytes);

    expect(metadata.sampleRate, sampleRate);
    expect(metadata.channels, channels);
    expect(metadata.duration, const Duration(seconds: 1));
  });

  test('reads STREAMINFO metadata from FLAC', () {
    const sampleRate = 48000;
    const channels = 2;
    const totalSamples = sampleRate;
    final bytes = Uint8List(42);

    _writeAscii(bytes, 0, 'fLaC');
    bytes[4] = 0x80;
    bytes[7] = 34;
    const body = 8;
    bytes[body + 10] = sampleRate >> 12;
    bytes[body + 11] = (sampleRate >> 4) & 0xff;
    bytes[body + 12] = ((sampleRate & 0x0f) << 4) | ((channels - 1) << 1);
    bytes[body + 13] = (totalSamples >> 32) & 0x0f;
    bytes[body + 14] = (totalSamples >> 24) & 0xff;
    bytes[body + 15] = (totalSamples >> 16) & 0xff;
    bytes[body + 16] = (totalSamples >> 8) & 0xff;
    bytes[body + 17] = totalSamples & 0xff;

    final metadata = AudioMetadata.parse('flac', bytes);

    expect(metadata.sampleRate, sampleRate);
    expect(metadata.channels, channels);
    expect(metadata.duration, const Duration(seconds: 1));
  });

  test('uses safe defaults for malformed or unsupported files', () {
    final malformed = AudioMetadata.parse('wav', Uint8List.fromList([1, 2]));
    final unsupported = AudioMetadata.parse('mp3', Uint8List(128));

    for (final metadata in [malformed, unsupported]) {
      expect(metadata.sampleRate, 16000);
      expect(metadata.channels, 1);
      expect(metadata.duration, const Duration(seconds: 1));
    }
  });
}

void _writeAscii(Uint8List bytes, int offset, String value) {
  bytes.setRange(offset, offset + value.length, value.codeUnits);
}
