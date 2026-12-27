import 'dart:typed_data';

/// Single source of truth for the TupiLingo RC2 neural TTS runtime contract.
///
/// Mirrors `backend/voice_pipeline/control_plane/g2p/rc2_tokens.py` and
/// `backend/voice_pipeline/scripts/export_rc2_onnx.py`.
abstract final class Rc2VoiceContract {
  /// Closed vocabulary size (`tokens.txt`, IDs `0..36`).
  static const int vocabSize = 37;

  /// Framing convention shared with Python and `sherpa-onnx`.
  static const String encodingMode = 'bos_eos_nopad';

  /// `add_blank` must remain `false` for `bos_eos_nopad` (`[1] + ids + [2]`).
  static const bool addBlank = false;

  /// Output audio format constants.
  static const int sampleRate = 22050;
  static const int channels = 1;
  static const int bitsPerSample = 16;

  /// Reserved token IDs in `tokens.txt`.
  static const int padId = 0;
  static const int bosId = 1;
  static const int eosId = 2;
  static const int spaceId = 3;

  /// Default VITS/Piper inference parameters.
  static const double defaultNoiseScale = 0.45;
  static const double defaultLengthScale = 1.0;
  static const double slowLengthScale = 1.25;
  static const double defaultNoiseW = 0.6;

  /// Exact order expected by the ONNX `scales` float32 input tensor:
  /// `[noise_scale, length_scale, noise_w]`.
  static const List<String> scalesOrder = <String>[
    'noise_scale',
    'length_scale',
    'noise_w',
  ];

  /// Linear fade-in / fade-out window applied during PCM16 WAV encoding.
  static const int fadeDurationMs = 5;

  /// Validates model metadata against the RC2 contract.
  ///
  /// Throws [VoiceContractMismatchException] on any divergence.
  static void validateMetadata({
    required int vocabSize,
    required String encodingMode,
    required int sampleRate,
    bool addBlank = false,
    List<String>? scalesOrder,
  }) {
    if (vocabSize != Rc2VoiceContract.vocabSize) {
      throw VoiceContractMismatchException(
        'Vocab size incompatível: esperado ${Rc2VoiceContract.vocabSize}, '
        'recebido $vocabSize.',
      );
    }
    if (encodingMode != Rc2VoiceContract.encodingMode) {
      throw VoiceContractMismatchException(
        'Encoding mode incompatível: esperado ${Rc2VoiceContract.encodingMode}, '
        'recebido $encodingMode.',
      );
    }
    if (addBlank != Rc2VoiceContract.addBlank) {
      throw VoiceContractMismatchException(
        'Flag add_blank incompatível: esperado ${Rc2VoiceContract.addBlank}, '
        'recebido $addBlank.',
      );
    }
    if (sampleRate != Rc2VoiceContract.sampleRate) {
      throw VoiceContractMismatchException(
        'Sample rate incompatível: esperado ${Rc2VoiceContract.sampleRate}, '
        'recebido $sampleRate.',
      );
    }
    if (scalesOrder != null && !_listEquals(scalesOrder, Rc2VoiceContract.scalesOrder)) {
      throw VoiceContractMismatchException(
        'Ordem do tensor scales incompatível: esperado '
        '${Rc2VoiceContract.scalesOrder}, recebido $scalesOrder.',
      );
    }
  }

  /// Validates an encoded `bos_eos_nopad` token ID sequence.
  ///
  /// Throws [VoiceContractMismatchException] when framing or token IDs are invalid.
  static void validateTokenIds(List<int> tokenIds) {
    if (tokenIds.length < 2) {
      throw VoiceContractMismatchException(
        'input_ids inválido: deve conter ao menos BOS ($bosId) e EOS ($eosId).',
      );
    }
    if (tokenIds.first != bosId || tokenIds.last != eosId) {
      throw VoiceContractMismatchException(
        'input_ids fora do contrato $encodingMode: esperado início=$bosId e '
        'fim=$eosId, recebido início=${tokenIds.first} e fim=${tokenIds.last}.',
      );
    }
    for (int i = 0; i < tokenIds.length; i++) {
      final int id = tokenIds[i];
      if (id < 0 || id >= vocabSize) {
        throw VoiceContractMismatchException(
          'Token ID fora da faixa [0, ${vocabSize - 1}] na posição $i: $id.',
        );
      }
    }
  }

  /// Validates the ONNX `scales` tensor order `[noise_scale, length_scale, noise_w]`.
  static void validateScales(List<double> scales) {
    if (scales.length != scalesOrder.length) {
      throw VoiceContractMismatchException(
        'Tensor scales deve ter ${scalesOrder.length} elementos na ordem '
        '$scalesOrder; recebido ${scales.length}.',
      );
    }
    final double noiseScale = scales[0];
    final double lengthScale = scales[1];
    final double noiseW = scales[2];
    if (!noiseScale.isFinite || noiseScale < 0) {
      throw VoiceContractMismatchException(
        'noise_scale (scales[0]) inválido: $noiseScale.',
      );
    }
    if (!lengthScale.isFinite || lengthScale <= 0) {
      throw VoiceContractMismatchException(
        'length_scale (scales[1]) inválido: $lengthScale.',
      );
    }
    if (!noiseW.isFinite || noiseW < 0) {
      throw VoiceContractMismatchException(
        'noise_w (scales[2]) inválido: $noiseW.',
      );
    }
  }

  static bool _listEquals(List<String> a, List<String> b) {
    if (a.length != b.length) return false;
    for (int i = 0; i < a.length; i++) {
      if (a[i] != b[i]) return false;
    }
    return true;
  }
}

/// Supported neural speech rate presets.
///
/// Duration changes are performed inside the neural acoustic model via
/// `length_scale`, never by time-stretching playback rate in the player.
enum SpeechSpeed {
  normal('normal', Rc2VoiceContract.defaultLengthScale),
  slow('slow', Rc2VoiceContract.slowLengthScale);

  const SpeechSpeed(this.id, this.lengthScale);

  final String id;
  final double lengthScale;
}

/// Base exception for voice runtime failures.
class VoiceEngineException implements Exception {
  const VoiceEngineException(this.message, {this.cause});

  final String message;
  final Object? cause;

  @override
  String toString() => 'VoiceEngineException: $message';
}

/// Thrown when no native neural TTS runtime is available on the device.
class VoiceUnavailableException extends VoiceEngineException {
  const VoiceUnavailableException(super.message, {super.cause});

  @override
  String toString() => 'VoiceUnavailableException: $message';
}

/// Thrown when a model file fails SHA-256 integrity validation or is missing.
class VoiceIntegrityException extends VoiceEngineException {
  const VoiceIntegrityException(super.message, {super.cause});

  @override
  String toString() => 'VoiceIntegrityException: $message';
}

/// Thrown when a model, manifest, or tensor violates the RC2 contract.
class VoiceContractMismatchException extends VoiceEngineException {
  const VoiceContractMismatchException(super.message, {super.cause});

  @override
  String toString() => 'VoiceContractMismatchException: $message';
}

/// Request sent to a [NeuralTtsEngine].
///
/// The ONNX `scales` tensor is always packed in the exact order:
/// `[noise_scale, length_scale, noise_w]`.
class TtsSynthesisRequest {
  TtsSynthesisRequest({
    required this.textTupi,
    required List<int> tokenIds,
    this.speed = SpeechSpeed.normal,
    this.noiseScale = Rc2VoiceContract.defaultNoiseScale,
    double? lengthScale,
    this.noiseW = Rc2VoiceContract.defaultNoiseW,
    this.modelVersion = 'rc2',
  })  : tokenIds = List<int>.unmodifiable(tokenIds),
        lengthScale = lengthScale ?? speed.lengthScale {
    assert(
      noiseScale.isFinite && noiseScale >= 0,
      'noise_scale (scales[0]) deve ser finito e >= 0.',
    );
    assert(
      this.lengthScale.isFinite && this.lengthScale > 0,
      'length_scale (scales[1]) deve ser finito e > 0.',
    );
    assert(
      noiseW.isFinite && noiseW >= 0,
      'noise_w (scales[2]) deve ser finito e >= 0.',
    );
  }

  final String textTupi;
  final List<int> tokenIds;
  final SpeechSpeed speed;
  final double noiseScale;
  final double lengthScale;
  final double noiseW;
  final String modelVersion;

  /// Ordered float parameters matching `Rc2VoiceContract.scalesOrder`:
  /// `['noise_scale', 'length_scale', 'noise_w']`.
  List<double> get scales => <double>[noiseScale, lengthScale, noiseW];

  /// Float32 view of [scales] ready to pass into ONNX Runtime.
  Float32List get scalesFloat32 => Float32List.fromList(scales);

  /// Validates both token IDs and inference scales against the RC2 contract.
  void validate() {
    Rc2VoiceContract.validateTokenIds(tokenIds);
    Rc2VoiceContract.validateScales(scales);
  }

  Map<String, Object?> toJson() => <String, Object?>{
        'textTupi': textTupi,
        'tokenIds': tokenIds,
        'speed': speed.id,
        'noiseScale': noiseScale,
        'lengthScale': lengthScale,
        'noiseW': noiseW,
        'modelVersion': modelVersion,
      };

  factory TtsSynthesisRequest.fromJson(Map<String, Object?> json) {
    final String speedId = (json['speed'] as String?) ?? SpeechSpeed.normal.id;
    final SpeechSpeed speed =
        speedId == SpeechSpeed.slow.id ? SpeechSpeed.slow : SpeechSpeed.normal;
    return TtsSynthesisRequest(
      textTupi: (json['textTupi'] as String?) ?? '',
      tokenIds: (json['tokenIds'] as List<dynamic>).cast<int>(),
      speed: speed,
      noiseScale: ((json['noiseScale'] as num?) ?? Rc2VoiceContract.defaultNoiseScale).toDouble(),
      lengthScale: ((json['lengthScale'] as num?) ?? speed.lengthScale).toDouble(),
      noiseW: ((json['noiseW'] as num?) ?? Rc2VoiceContract.defaultNoiseW).toDouble(),
      modelVersion: (json['modelVersion'] as String?) ?? 'rc2',
    );
  }
}

/// Output produced by a [NeuralTtsEngine] synthesis call.
class TtsSynthesisResult {
  TtsSynthesisResult({
    required this.wavBytes,
    required this.sampleRate,
    required this.duration,
    required this.modelVersion,
    required this.speed,
    required this.isFake,
    List<String> droppedOovSymbols = const <String>[],
    List<double> scalesUsed = const <double>[],
  })  : droppedOovSymbols = List<String>.unmodifiable(droppedOovSymbols),
        scalesUsed = List<double>.unmodifiable(scalesUsed);

  final Uint8List wavBytes;
  final int sampleRate;
  final Duration duration;
  final String modelVersion;
  final SpeechSpeed speed;
  final bool isFake;
  final List<String> droppedOovSymbols;
  final List<double> scalesUsed;
}

/// Contract implemented by native ONNX, fake test, and unavailable fallback engines.
abstract interface class NeuralTtsEngine {
  /// Whether a model is validated, loaded, and ready for synthesis.
  bool get isReady;

  /// Whether this runtime can execute synthesis on the current platform.
  bool get isAvailable;

  /// Whether this engine generates deterministic fake audio for testing.
  bool get isFake;

  /// Version identifier of the active or configured model.
  String get modelVersion;

  /// Validates integrity and contract metadata before loading the `.onnx` model.
  Future<void> loadModel({
    required String modelPath,
    required String expectedSha256,
    required String modelVersion,
    int? vocabSize,
    String? encodingMode,
    int? sampleRate,
  });

  /// Synthesizes a valid PCM16 mono 22050 Hz WAV buffer from [request].
  Future<TtsSynthesisResult> synthesize(TtsSynthesisRequest request);

  /// Releases native or isolate resources deterministically.
  Future<void> dispose();
}
