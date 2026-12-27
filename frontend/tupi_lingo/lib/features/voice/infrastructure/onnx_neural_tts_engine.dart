import 'dart:io';
import 'dart:isolate';
import 'dart:typed_data';

import '../domain/tts_contract.dart';
import '../domain/wav_encoder.dart';
import 'voice_synthesis_isolate.dart';

/// Injectable native runtime bridge for `sherpa-onnx` or `onnxruntime`.
abstract interface class OnnxNativeBridge {
  /// Whether the underlying native library is loaded and callable.
  bool get isSupported;

  /// Loads a verified `.onnx` file matching the validated RC2 contract.
  Future<void> loadModel({
    required String modelPath,
    required int vocabSize,
    required String encodingMode,
    required int sampleRate,
  });

  /// Runs acoustic inference using tensor order `[noise_scale, length_scale, noise_w]`.
  Future<Float32List> synthesize({
    required List<int> inputIds,
    required int inputLength,
    required Float32List scales,
  });

  /// Releases native session handles.
  Future<void> dispose();
}

/// Production [NeuralTtsEngine] adapter for `sherpa-onnx` / `onnxruntime`.
///
/// Validates both the RC2 contract (`vocab_size == 37`,
/// `encoding_mode == 'bos_eos_nopad'`, `sample_rate == 22050`) and the file's
/// SHA-256 digest before calling into the native bridge.
///
/// When no native bridge is supplied (or [OnnxNativeBridge.isSupported] is `false`),
/// this engine explicitly reports [isAvailable] == `false` and throws
/// [VoiceUnavailableException] — it never fakes synthesis in production.
class OnnxNeuralTtsEngine implements NeuralTtsEngine {
  OnnxNeuralTtsEngine({
    this._bridge,
    this._workerIsolate,
    this._isolateSynthesizer,
  });

  static final RegExp _sha256HexRe = RegExp(r'^[0-9a-fA-F]{64}$');

  final OnnxNativeBridge? _bridge;
  final VoiceSynthesisIsolate? _workerIsolate;
  final VoiceIsolateSynthesizer? _isolateSynthesizer;
  VoiceSynthesisIsolate? _ownedWorkerIsolate;
  bool _isReady = false;
  bool _disposed = false;
  String _modelVersion = '';

  @override
  bool get isAvailable =>
      !_disposed &&
      ((_bridge?.isSupported ?? false) ||
          _workerIsolate != null ||
          _isolateSynthesizer != null);

  @override
  bool get isReady => isAvailable && _isReady;

  @override
  bool get isFake => false;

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
      throw const VoiceEngineException('OnnxNeuralTtsEngine já foi descartado.');
    }

    final OnnxNativeBridge? bridge = _bridge;
    final bool hasBridge = bridge != null && bridge.isSupported;
    final bool hasIsolateBackend = _workerIsolate != null || _isolateSynthesizer != null;
    if (!hasBridge && !hasIsolateBackend) {
      _isReady = false;
      throw const VoiceUnavailableException(
        'Runtime nativo ONNX/sherpa-onnx indisponível neste dispositivo.',
      );
    }

    // 1. Validate RC2 contract BEFORE touching or loading the native model.
    final int resolvedVocabSize = vocabSize ?? Rc2VoiceContract.vocabSize;
    final String resolvedEncodingMode = encodingMode ?? Rc2VoiceContract.encodingMode;
    final int resolvedSampleRate = sampleRate ?? Rc2VoiceContract.sampleRate;
    Rc2VoiceContract.validateMetadata(
      vocabSize: resolvedVocabSize,
      encodingMode: resolvedEncodingMode,
      sampleRate: resolvedSampleRate,
    );

    // 2. Validate expected SHA-256 digest and file existence.
    final String normalizedExpected = expectedSha256.trim().toLowerCase();
    if (!_sha256HexRe.hasMatch(normalizedExpected)) {
      _isReady = false;
      throw VoiceIntegrityException(
        'SHA-256 esperado inválido (requer 64 caracteres hexadecimais): "$expectedSha256".',
      );
    }

    final File modelFile = File(modelPath);
    if (!await modelFile.exists()) {
      _isReady = false;
      throw VoiceIntegrityException('Arquivo do modelo não encontrado: $modelPath.');
    }

    final String actualSha256 = await computeFileSha256InIsolate(modelPath);
    if (actualSha256 != normalizedExpected) {
      _isReady = false;
      throw VoiceIntegrityException(
        'Integridade SHA-256 falhou para $modelPath: esperado $normalizedExpected, '
        'obtido $actualSha256.',
      );
    }

    // 3. Load validated model inside native runtime (or spawn dedicated worker isolate).
    _isReady = false;
    if (hasBridge) {
      await bridge.loadModel(
        modelPath: modelPath,
        vocabSize: resolvedVocabSize,
        encodingMode: resolvedEncodingMode,
        sampleRate: resolvedSampleRate,
      );
    }
    if (_isolateSynthesizer != null && _ownedWorkerIsolate == null) {
      _ownedWorkerIsolate = await VoiceSynthesisIsolate.spawn(
        synthesizer: _isolateSynthesizer,
        useFakeEngine: false,
      );
    }
    _modelVersion = modelVersion;
    _isReady = true;
  }

  @override
  Future<TtsSynthesisResult> synthesize(TtsSynthesisRequest request) async {
    if (_disposed) {
      throw const VoiceEngineException('OnnxNeuralTtsEngine já foi descartado.');
    }
    final OnnxNativeBridge? bridge = _bridge;
    final VoiceSynthesisIsolate? activeIsolate = _ownedWorkerIsolate ?? _workerIsolate;
    final bool hasBridge = bridge != null && bridge.isSupported;
    if (!hasBridge && activeIsolate == null) {
      throw const VoiceUnavailableException(
        'Runtime nativo ONNX/sherpa-onnx indisponível neste dispositivo.',
      );
    }
    if (!_isReady) {
      throw const VoiceUnavailableException(
        'Modelo ONNX RC2 ainda não foi carregado e validado.',
      );
    }

    if (activeIsolate != null && !hasBridge) {
      return activeIsolate.synthesizeRequest(request);
    }

    // Run request validation and OOV scanning off the Flutter UI thread.
    final List<String> droppedOov = await Isolate.run<List<String>>(() {
      request.validate();
      return detectDroppedOovSymbols(request.textTupi);
    });
    final Float32List scales = request.scalesFloat32;

    final Float32List samples = await bridge!.synthesize(
      inputIds: request.tokenIds,
      inputLength: request.tokenIds.length,
      scales: scales,
    );

    // Encode Float32 PCM samples to WAV RIFF PCM16 mono off the Flutter UI thread.
    final (Uint8List wavBytes, int durationMicros) =
        await Isolate.run<(Uint8List, int)>(() {
      final Uint8List encoded = WavEncoder.encodePcm16Mono(
        samples,
        sampleRate: Rc2VoiceContract.sampleRate,
        fadeDurationMs: Rc2VoiceContract.fadeDurationMs,
      );
      final Duration dur = WavEncoder.durationForSampleCount(
        samples.length,
        sampleRate: Rc2VoiceContract.sampleRate,
      );
      return (encoded, dur.inMicroseconds);
    });

    return TtsSynthesisResult(
      wavBytes: wavBytes,
      sampleRate: Rc2VoiceContract.sampleRate,
      duration: Duration(microseconds: durationMicros),
      modelVersion: request.modelVersion.isNotEmpty ? request.modelVersion : _modelVersion,
      speed: request.speed,
      isFake: false,
      droppedOovSymbols: droppedOov,
      scalesUsed: <double>[scales[0], scales[1], scales[2]],
    );
  }

  @override
  Future<void> dispose() async {
    if (_disposed) return;
    _disposed = true;
    _isReady = false;
    _modelVersion = '';
    final VoiceSynthesisIsolate? owned = _ownedWorkerIsolate;
    _ownedWorkerIsolate = null;
    await owned?.dispose();
    await _bridge?.dispose();
  }
}
