import 'dart:io';
import 'dart:math' as math;
import 'dart:typed_data';

import '../domain/tts_contract.dart';
import '../domain/wav_encoder.dart';
import 'voice_synthesis_isolate.dart';

/// Deterministic in-memory [NeuralTtsEngine] strictly for automated tests and
/// offline UI demos. Always reports [isFake] == `true`.
class FakeNeuralTtsEngine implements NeuralTtsEngine {
  FakeNeuralTtsEngine({
    this._modelVersion = 'rc2-fake',
    bool initiallyReady = true,
    this.verifyModelFileWhenPresent = true,
    this.injectTestSamples,
  }) : _isReady = initiallyReady;

  final bool verifyModelFileWhenPresent;

  /// Optional test hook allowing injection of raw samples (e.g., NaN / clipping tests).
  final Float32List Function(TtsSynthesisRequest request)? injectTestSamples;

  String _modelVersion;
  bool _isReady;
  bool _disposed = false;

  /// Last request received by [synthesize], captured for test assertions.
  TtsSynthesisRequest? lastRequest;

  /// Exact tensor snapshots captured from the last [synthesize] call.
  List<int>? lastInputIds;
  int? lastInputLength;
  Float32List? lastScales;

  /// Number of successful [synthesize] calls.
  int synthesizeCallCount = 0;

  @override
  bool get isAvailable => !_disposed;

  @override
  bool get isReady => !_disposed && _isReady;

  @override
  bool get isFake => true;

  @override
  String get modelVersion => _modelVersion;

  @override
  Future<void> loadModel({
    required String modelPath,
    required String expectedSha256,
    required String modelVersion,
    int? vocabSize,
    String? encodingMode,
    int? sampleRate,
  }) async {
    if (_disposed) {
      throw const VoiceEngineException('FakeNeuralTtsEngine já foi descartado.');
    }

    Rc2VoiceContract.validateMetadata(
      vocabSize: vocabSize ?? Rc2VoiceContract.vocabSize,
      encodingMode: encodingMode ?? Rc2VoiceContract.encodingMode,
      sampleRate: sampleRate ?? Rc2VoiceContract.sampleRate,
    );

    if (verifyModelFileWhenPresent && modelPath.isNotEmpty) {
      final File modelFile = File(modelPath);
      if (await modelFile.exists()) {
        final String actualHex = await computeFileSha256InIsolate(modelPath);
        final String expectedHex = expectedSha256.trim().toLowerCase();
        if (expectedHex.isEmpty || actualHex != expectedHex) {
          _isReady = false;
          throw VoiceIntegrityException(
            'Divergência SHA-256 para $modelPath: esperado $expectedHex, '
            'obtido $actualHex.',
          );
        }
      }
    }

    _modelVersion = modelVersion;
    _isReady = true;
  }

  @override
  Future<TtsSynthesisResult> synthesize(TtsSynthesisRequest request) async {
    if (_disposed) {
      throw const VoiceEngineException('FakeNeuralTtsEngine já foi descartado.');
    }
    if (!_isReady) {
      throw const VoiceUnavailableException(
        'FakeNeuralTtsEngine ainda não está carregado.',
      );
    }

    // Validate exact RC2 tensor contract.
    request.validate();
    final List<int> inputIds = List<int>.from(request.tokenIds, growable: false);
    final int inputLength = inputIds.length;
    final Float32List scales = request.scalesFloat32;

    if (inputIds.first != Rc2VoiceContract.bosId ||
        inputIds.last != Rc2VoiceContract.eosId) {
      throw VoiceContractMismatchException(
        'input_ids deve começar com ${Rc2VoiceContract.bosId} e terminar com '
        '${Rc2VoiceContract.eosId}.',
      );
    }
    if (inputLength != inputIds.length) {
      throw VoiceContractMismatchException(
        'input_lengths ($inputLength) deve ser igual a input_ids.length (${inputIds.length}).',
      );
    }
    if (scales.length != 3) {
      throw VoiceContractMismatchException(
        'scales deve ter exatamente 3 elementos na ordem '
        '${Rc2VoiceContract.scalesOrder}.',
      );
    }

    lastRequest = request;
    lastInputIds = inputIds;
    lastInputLength = inputLength;
    lastScales = Float32List.fromList(scales);
    synthesizeCallCount += 1;

    final List<String> droppedOov = detectDroppedOovSymbols(request.textTupi);
    final Float32List rawSamples = injectTestSamples != null
        ? injectTestSamples!(request)
        : _synthesizeSineWave(inputIds, scales);

    final Uint8List wavBytes = WavEncoder.encodePcm16Mono(
      rawSamples,
      sampleRate: Rc2VoiceContract.sampleRate,
      fadeDurationMs: Rc2VoiceContract.fadeDurationMs,
    );
    final Duration duration = WavEncoder.durationForSampleCount(
      rawSamples.length,
      sampleRate: Rc2VoiceContract.sampleRate,
    );

    return TtsSynthesisResult(
      wavBytes: wavBytes,
      sampleRate: Rc2VoiceContract.sampleRate,
      duration: duration,
      modelVersion: request.modelVersion.isNotEmpty ? request.modelVersion : _modelVersion,
      speed: request.speed,
      isFake: true,
      droppedOovSymbols: droppedOov,
      scalesUsed: <double>[scales[0], scales[1], scales[2]],
    );
  }

  Float32List _synthesizeSineWave(List<int> inputIds, Float32List scales) {
    final double lengthScale = scales[1];
    const int sampleRate = Rc2VoiceContract.sampleRate;
    final int baseSamples = math.max(2205, inputIds.length * 990);
    final int totalSamples = math.max(1, (baseSamples * lengthScale).round());
    final Float32List out = Float32List(totalSamples);
    const double baseFreq = 261.63;
    const double amplitude = 0.4;

    for (int i = 0; i < totalSamples; i++) {
      final int tokenId = inputIds[(i * inputIds.length) ~/ totalSamples];
      final double freq = baseFreq + (tokenId % 8) * 14.0;
      out[i] = (amplitude * math.sin(2.0 * math.pi * freq * (i / sampleRate))).toDouble();
    }
    return out;
  }

  @override
  Future<void> dispose() async {
    _disposed = true;
    _isReady = false;
  }
}
