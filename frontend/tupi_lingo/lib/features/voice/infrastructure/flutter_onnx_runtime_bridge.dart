import 'dart:typed_data';

import 'package:flutter/foundation.dart' show kIsWeb;
import 'package:flutter_onnxruntime/flutter_onnxruntime.dart';

import '../domain/tts_contract.dart';
import 'onnx_neural_tts_engine.dart';

/// Concrete [OnnxNativeBridge] backed by `package:flutter_onnxruntime`.
///
/// Tensor contract (matches `export_rc2_onnx.py` and `rc2_tokens.py`):
/// - `input`: `int64` shape `[1, T]` (`bos_eos_nopad`: `[1] + ids + [2]`)
/// - `input_lengths`: `int64` shape `[1]` (`[T]`)
/// - `scales`: `float32` shape `[3]` (`[noise_scale, length_scale, noise_w]`)
/// - output `output`: `float32` mono waveform at `22050 Hz`
///
/// On Web, `Int64List` tensors are not supported by `flutter_onnxruntime`, so
/// [isSupported] returns `false` and the app falls back cleanly without faking audio.
class FlutterOnnxRuntimeBridge implements OnnxNativeBridge {
  FlutterOnnxRuntimeBridge({OnnxRuntime? runtime})
      : _runtime = runtime ?? OnnxRuntime();

  static const String inputTensorName = 'input';
  static const String inputLengthsTensorName = 'input_lengths';
  static const String scalesTensorName = 'scales';
  static const String outputTensorName = 'output';

  final OnnxRuntime _runtime;
  OrtSession? _session;
  bool _disposed = false;

  @override
  bool get isSupported => !kIsWeb && !_disposed;

  /// Whether a native ONNX session is currently open.
  bool get hasOpenSession => _session != null;

  @override
  Future<void> loadModel({
    required String modelPath,
    required int vocabSize,
    required String encodingMode,
    required int sampleRate,
  }) async {
    if (_disposed) {
      throw const VoiceEngineException(
        'FlutterOnnxRuntimeBridge já foi descartado.',
      );
    }
    if (!isSupported) {
      throw const VoiceUnavailableException(
        'Inferência ONNX com tensores int64 não é suportada nesta plataforma.',
      );
    }

    Rc2VoiceContract.validateMetadata(
      vocabSize: vocabSize,
      encodingMode: encodingMode,
      sampleRate: sampleRate,
    );

    final OrtSession? previous = _session;
    _session = null;
    if (previous != null) {
      await previous.close();
    }

    final OrtSessionOptions options = OrtSessionOptions(
      providers: const <OrtProvider>[OrtProvider.CPU],
    );
    _session = await _runtime.createSession(modelPath, options: options);
  }

  @override
  Future<Float32List> synthesize({
    required List<int> inputIds,
    required int inputLength,
    required Float32List scales,
  }) async {
    if (_disposed) {
      throw const VoiceEngineException(
        'FlutterOnnxRuntimeBridge já foi descartado.',
      );
    }
    final OrtSession? session = _session;
    if (session == null) {
      throw const VoiceUnavailableException(
        'Sessão ONNX nativa ainda não foi inicializada.',
      );
    }
    if (inputIds.isEmpty || inputIds.length != inputLength) {
      throw ArgumentError(
        'inputIds (${inputIds.length}) deve coincidir com inputLength ($inputLength) e não ser vazio.',
      );
    }
    if (scales.length != 3) {
      throw ArgumentError(
        'scales deve conter exatamente 3 valores float32 na ordem [noise_scale, length_scale, noise_w].',
      );
    }

    OrtValue? inputTensor;
    OrtValue? inputLengthsTensor;
    OrtValue? scalesTensor;
    Map<String, OrtValue>? outputs;

    try {
      inputTensor = await OrtValue.fromList(
        Int64List.fromList(inputIds),
        <int>[1, inputLength],
      );
      inputLengthsTensor = await OrtValue.fromList(
        Int64List.fromList(<int>[inputLength]),
        <int>[1],
      );
      scalesTensor = await OrtValue.fromList(
        Float32List.fromList(<double>[scales[0], scales[1], scales[2]]),
        <int>[3],
      );

      final Map<String, OrtValue> inputs = <String, OrtValue>{
        inputTensorName: inputTensor,
        inputLengthsTensorName: inputLengthsTensor,
        scalesTensorName: scalesTensor,
      };

      outputs = await session.run(inputs);
      final OrtValue? outputTensor = outputs[outputTensorName] ??
          (session.outputNames.isNotEmpty
              ? outputs[session.outputNames.first]
              : null);
      if (outputTensor == null) {
        throw const VoiceEngineException(
          'Modelo ONNX não retornou o tensor de saída esperado ("output").',
        );
      }

      final List<dynamic> flat = await outputTensor.asFlattenedList();
      final Float32List samples = Float32List(flat.length);
      for (int i = 0; i < flat.length; i++) {
        final dynamic v = flat[i];
        samples[i] = v is num ? v.toDouble() : 0.0;
      }
      return samples;
    } finally {
      if (outputs != null) {
        for (final OrtValue tensor in outputs.values) {
          try {
            await tensor.dispose();
          } catch (_) {
            // Garante que falha em um tensor não impeça a liberação dos demais.
          }
        }
      }
      if (inputTensor != null) {
        try {
          await inputTensor.dispose();
        } catch (_) {}
      }
      if (inputLengthsTensor != null) {
        try {
          await inputLengthsTensor.dispose();
        } catch (_) {}
      }
      if (scalesTensor != null) {
        try {
          await scalesTensor.dispose();
        } catch (_) {}
      }
    }
  }

  @override
  Future<void> dispose() async {
    if (_disposed) return;
    _disposed = true;
    final OrtSession? session = _session;
    _session = null;
    if (session != null) {
      await session.close();
    }
  }
}
