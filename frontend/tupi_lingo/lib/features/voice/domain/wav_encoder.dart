import 'dart:typed_data';

import 'tts_contract.dart';

/// Encodes normalized mono Float32 audio into a standard RIFF PCM16 WAV buffer.
///
/// Guarantees:
/// - Non-finite samples (`NaN`, `+Infinity`, `-Infinity`) are replaced with `0.0`.
/// - Values are clamped to `[-1.0, 1.0]`.
/// - Linear fade-in and fade-out of [Rc2VoiceContract.fadeDurationMs] ms (default `5 ms`)
///   prevent DC/step clicks at utterance boundaries.
abstract final class WavEncoder {
  static const int headerSizeBytes = 44;

  /// Encodes [samples] as a little-endian PCM16 mono WAV file.
  static Uint8List encodePcm16Mono(
    Float32List samples, {
    int sampleRate = Rc2VoiceContract.sampleRate,
    int fadeDurationMs = Rc2VoiceContract.fadeDurationMs,
  }) {
    if (sampleRate <= 0) {
      throw ArgumentError.value(sampleRate, 'sampleRate', 'Deve ser > 0.');
    }
    if (fadeDurationMs < 0) {
      throw ArgumentError.value(fadeDurationMs, 'fadeDurationMs', 'Deve ser >= 0.');
    }

    final int numSamples = samples.length;
    final int dataSizeBytes = numSamples * (Rc2VoiceContract.bitsPerSample ~/ 8);
    final int byteRate = sampleRate * Rc2VoiceContract.channels * (Rc2VoiceContract.bitsPerSample ~/ 8);
    final int blockAlign = Rc2VoiceContract.channels * (Rc2VoiceContract.bitsPerSample ~/ 8);

    final Uint8List out = Uint8List(headerSizeBytes + dataSizeBytes);
    final ByteData view = ByteData.sublistView(out);

    // RIFF chunk descriptor
    _writeAscii(out, 0, 'RIFF');
    view.setUint32(4, 36 + dataSizeBytes, Endian.little);
    _writeAscii(out, 8, 'WAVE');

    // fmt sub-chunk (PCM = 1, mono = 1, 16-bit)
    _writeAscii(out, 12, 'fmt ');
    view.setUint32(16, 16, Endian.little);
    view.setUint16(20, 1, Endian.little);
    view.setUint16(22, Rc2VoiceContract.channels, Endian.little);
    view.setUint32(24, sampleRate, Endian.little);
    view.setUint32(28, byteRate, Endian.little);
    view.setUint16(32, blockAlign, Endian.little);
    view.setUint16(34, Rc2VoiceContract.bitsPerSample, Endian.little);

    // data sub-chunk
    _writeAscii(out, 36, 'data');
    view.setUint32(40, dataSizeBytes, Endian.little);

    if (numSamples == 0) {
      return out;
    }

    int fadeSamples = ((sampleRate * fadeDurationMs) / 1000.0).round();
    if (fadeSamples * 2 > numSamples) {
      fadeSamples = numSamples ~/ 2;
    }

    for (int i = 0; i < numSamples; i++) {
      final double raw = samples[i];
      double s = raw.isFinite ? raw : 0.0;
      if (s > 1.0) {
        s = 1.0;
      } else if (s < -1.0) {
        s = -1.0;
      }

      if (fadeSamples > 0) {
        if (i < fadeSamples) {
          s *= i / fadeSamples;
        } else if (i >= numSamples - fadeSamples) {
          final int tailIndex = numSamples - 1 - i;
          s *= tailIndex / fadeSamples;
        }
      }

      int pcm = (s * 32767.0).round();
      if (pcm > 32767) {
        pcm = 32767;
      } else if (pcm < -32768) {
        pcm = -32768;
      }
      view.setInt16(headerSizeBytes + (i * 2), pcm, Endian.little);
    }

    return out;
  }

  /// Computes audio [Duration] for a sample buffer length and sample rate.
  static Duration durationForSampleCount(
    int sampleCount, {
    int sampleRate = Rc2VoiceContract.sampleRate,
  }) {
    if (sampleCount <= 0 || sampleRate <= 0) {
      return Duration.zero;
    }
    final int microseconds = (sampleCount * Duration.microsecondsPerSecond / sampleRate).round();
    return Duration(microseconds: microseconds);
  }

  static void _writeAscii(Uint8List target, int offset, String value) {
    for (int i = 0; i < value.length; i++) {
      target[offset + i] = value.codeUnitAt(i);
    }
  }
}
