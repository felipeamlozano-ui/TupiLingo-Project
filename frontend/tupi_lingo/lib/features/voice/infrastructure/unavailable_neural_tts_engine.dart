import '../domain/tts_contract.dart';

/// Explicit production fallback used when no native ONNX runtime is bundled.
///
/// Never simulates or fakes audio playback.
class UnavailableNeuralTtsEngine implements NeuralTtsEngine {
  UnavailableNeuralTtsEngine({
    this.reason =
        'Áudio neural offline indisponível neste build (bridge nativo sherpa-onnx/onnxruntime ausente).',
  });

  final String reason;

  @override
  bool get isReady => false;

  @override
  bool get isAvailable => false;

  @override
  bool get isFake => false;

  @override
  String get modelVersion => 'unavailable';

  @override
  Future<void> loadModel({
    required String modelPath,
    required String expectedSha256,
    required String modelVersion,
    int? vocabSize,
    String? encodingMode,
    int? sampleRate,
  }) async {
    throw VoiceUnavailableException(reason);
  }

  @override
  Future<TtsSynthesisResult> synthesize(TtsSynthesisRequest request) async {
    throw VoiceUnavailableException(reason);
  }

  @override
  Future<void> dispose() async {}
}
