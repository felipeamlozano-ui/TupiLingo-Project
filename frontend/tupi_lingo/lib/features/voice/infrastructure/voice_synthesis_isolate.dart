import 'dart:async';
import 'dart:io';
import 'dart:isolate';
import 'dart:math' as math;
import 'dart:typed_data';

import 'package:crypto/crypto.dart';

import '../../phonology/domain/services/ipa_converter.dart';
import '../domain/tts_contract.dart';
import '../domain/wav_encoder.dart';

/// Computes the lowercase hex SHA-256 digest of [filePath] inside a worker isolate
/// so hashing large (20–31 MB) `.onnx` models never blocks the Flutter UI thread.
Future<String> computeFileSha256InIsolate(String filePath) {
  return Isolate.run<String>(() async {
    final File file = File(filePath);
    final Digest digest = await sha256.bind(file.openRead()).first;
    return digest.toString().toLowerCase();
  });
}

/// Top-level or static synthesizer callback executed inside [VoiceSynthesisIsolate].
///
/// Must be sendable across Dart isolates (top-level or static function reference).
typedef VoiceIsolateSynthesizer = Float32List Function(
  List<int> inputIds,
  int inputLength,
  Float32List scales,
);

/// Deterministic float32 sine wave generator for explicit fake/test isolate runs.
Float32List generateDeterministicFakeWaveform(
  List<int> inputIds,
  int inputLength,
  Float32List scales,
) {
  Rc2VoiceContract.validateTokenIds(inputIds);
  if (inputLength != inputIds.length) {
    throw VoiceContractMismatchException(
      'input_lengths ($inputLength) difere de input_ids.length (${inputIds.length}).',
    );
  }
  Rc2VoiceContract.validateScales(<double>[scales[0], scales[1], scales[2]]);

  final double lengthScale = scales[1];
  const int sampleRate = Rc2VoiceContract.sampleRate;
  const int minSamples = 2205; // 100 ms minimum floor
  final int samplesPerToken = (sampleRate * 0.045 * lengthScale).round();
  final int totalSamples = math.max(minSamples, inputLength * samplesPerToken);

  final Float32List pcm = Float32List(totalSamples);
  const double baseFreqHz = 220.0;
  const double amplitude = 0.35;
  final int tokenSpan = math.max(1, totalSamples ~/ math.max(1, inputLength));

  for (int i = 0; i < totalSamples; i++) {
    final int tokenIdx = math.min(inputLength - 1, i ~/ tokenSpan);
    final int tokenId = inputIds[tokenIdx];
    final double freq = baseFreqHz + ((tokenId % 12) * 18.0);
    final double t = i / sampleRate;
    pcm[i] = (amplitude * math.sin(2.0 * math.pi * freq * t)).toDouble();
  }
  return pcm;
}

final RegExp _oovWhitespaceRe = RegExp(r'\s+');
final RegExp _oovPunctCharsRe = RegExp(r'[.,!?;:…"\x27()\[\]{}«»—–\-/\\]');
const Set<String> _oovAcceptedSingleLetters = <String>{
  'a', 'b', 'c', 'd', 'e', 'f', 'g', 'h', 'i', 'j', 'k', 'l', 'm', 'n',
  'o', 'p', 'r', 's', 't', 'u', 'v', 'w', 'x', 'y', 'z',
  'á', 'é', 'í', 'ó', 'ú', 'ý', 'â', 'ê', 'ô', 'î', 'û',
  'ã', 'ẽ', 'ĩ', 'õ', 'ũ', 'ỹ', 'ŷ', 'ñ', 'ç', 'ɡ',
};

/// Detects graphemes/symbols in [text] that are dropped by [IPAConverter] because
/// they cannot be mapped to the closed 37-symbol RC2 vocabulary.
///
/// Standard whitespace and edge/inline punctuation are ignored (not reported as OOV).
List<String> detectDroppedOovSymbols(String text) {
  if (text.trim().isEmpty) return const <String>[];

  final String normalized = _normalizeCombiningForOov(text.toLowerCase())
      .replaceAll('’', "'")
      .replaceAll('\u02bc', "'")
      .replaceAll('`', "'")
      .replaceAll('´', "'");

  final List<String> dropped = <String>[];

  for (final String word in normalized.split(_oovWhitespaceRe)) {
    if (word.isEmpty) continue;
    final List<int> runes = word.runes.toList(growable: false);
    final int n = runes.length;
    int r = 0;
    while (r < n) {
      final int codePoint = runes[r];
      final String ch = String.fromCharCode(codePoint);
      final int nextCp = r + 1 < n ? runes[r + 1] : -1;

      // Multi-char digraphs containing h/q that map cleanly in IPAConverter.
      if (ch == 'n' && nextCp == 0x68 /* 'h' */) {
        r += 2;
        continue;
      }
      if (ch == 'c' && nextCp == 0x68 /* 'h' */) {
        r += 2;
        continue;
      }
      if (ch == 'q' && (nextCp == 0x75 /* 'u' */ || nextCp == 0xFB /* 'û' */)) {
        r += 2;
        continue;
      }

      if (ch == "'" || _oovPunctCharsRe.hasMatch(ch)) {
        r += 1;
        continue;
      }

      if (_oovAcceptedSingleLetters.contains(ch)) {
        r += 1;
        continue;
      }

      dropped.add(ch);
      r += 1;
    }
  }
  return dropped;
}

String _normalizeCombiningForOov(String input) {
  return input
      .replaceAll('a\u0303', 'ã')
      .replaceAll('e\u0303', 'ẽ')
      .replaceAll('i\u0303', 'ĩ')
      .replaceAll('o\u0303', 'õ')
      .replaceAll('u\u0303', 'ũ')
      .replaceAll('y\u0303', 'ỹ')
      .replaceAll('a\u0301', 'á')
      .replaceAll('e\u0301', 'é')
      .replaceAll('i\u0301', 'í')
      .replaceAll('o\u0301', 'ó')
      .replaceAll('u\u0301', 'ú')
      .replaceAll('y\u0301', 'ý')
      .replaceAll('a\u0302', 'â')
      .replaceAll('e\u0302', 'ê')
      .replaceAll('i\u0302', 'î')
      .replaceAll('o\u0302', 'ô')
      .replaceAll('u\u0302', 'û')
      .replaceAll('y\u0302', 'ŷ')
      .replaceAll('n\u0303', 'ñ')
      .replaceAll('c\u0327', 'ç');
}

class _IsolateInitConfig {
  const _IsolateInitConfig({
    required this.mainSendPort,
    required this.useFakeEngine,
    required this.synthesizer,
  });

  final SendPort mainSendPort;
  final bool useFakeEngine;
  final VoiceIsolateSynthesizer? synthesizer;
}

class _IsolateSynthesisCommand {
  const _IsolateSynthesisCommand({
    required this.id,
    required this.textTupi,
    required this.tokenIds,
    required this.speedId,
    required this.noiseScale,
    required this.lengthScale,
    required this.noiseW,
    required this.modelVersion,
  });

  final int id;
  final String textTupi;
  final List<int>? tokenIds;
  final String speedId;
  final double noiseScale;
  final double lengthScale;
  final double noiseW;
  final String modelVersion;
}

class _IsolateShutdownCommand {
  const _IsolateShutdownCommand();
}

class _IsolateSynthesisResponse {
  const _IsolateSynthesisResponse.ok({
    required this.id,
    required this.wavBytes,
    required this.sampleRate,
    required this.durationMicros,
    required this.modelVersion,
    required this.speedId,
    required this.isFake,
    required this.droppedOovSymbols,
    required this.scalesUsed,
  })  : errorType = null,
        errorMessage = null;

  const _IsolateSynthesisResponse.error({
    required this.id,
    required this.errorType,
    required this.errorMessage,
  })  : wavBytes = null,
        sampleRate = 0,
        durationMicros = 0,
        modelVersion = '',
        speedId = '',
        isFake = false,
        droppedOovSymbols = const <String>[],
        scalesUsed = const <double>[];

  final int id;
  final TransferableTypedData? wavBytes;
  final int sampleRate;
  final int durationMicros;
  final String modelVersion;
  final String speedId;
  final bool isFake;
  final List<String> droppedOovSymbols;
  final List<double> scalesUsed;
  final String? errorType;
  final String? errorMessage;
}

/// Runs RC2 tokenization, OOV detection, waveform synthesis, and PCM16 WAV encoding
/// inside a dedicated background [Isolate] off the Flutter UI thread.
class VoiceSynthesisIsolate {
  VoiceSynthesisIsolate._({
    required this._isolate,
    required this._receivePort,
    required this._subscription,
    required this._commandPort,
    required this.isFake,
  });

  final Isolate _isolate;
  final ReceivePort _receivePort;
  final StreamSubscription<dynamic> _subscription;
  final SendPort _commandPort;

  /// Whether this isolate uses the explicit deterministic fake synthesizer.
  final bool isFake;

  final Map<int, Completer<TtsSynthesisResult>> _pending =
      <int, Completer<TtsSynthesisResult>>{};
  int _nextId = 1;
  bool _disposed = false;

  bool get isDisposed => _disposed;

  /// Spawns a dedicated synthesis isolate.
  ///
  /// Production callers must provide a real native [synthesizer]. To run
  /// deterministic fake synthesis in tests, pass `useFakeEngine: true` explicitly.
  static Future<VoiceSynthesisIsolate> spawn({
    VoiceIsolateSynthesizer? synthesizer,
    bool useFakeEngine = false,
  }) async {
    final ReceivePort receivePort = ReceivePort();
    final Completer<SendPort> readyCompleter = Completer<SendPort>();
    late final VoiceSynthesisIsolate instance;

    final StreamSubscription<dynamic> subscription = receivePort.listen(
      (dynamic message) {
        if (message is SendPort && !readyCompleter.isCompleted) {
          readyCompleter.complete(message);
          return;
        }
        if (message is _IsolateSynthesisResponse) {
          instance._handleResponse(message);
        }
      },
      onError: (Object error, StackTrace stackTrace) {
        if (!readyCompleter.isCompleted) {
          readyCompleter.completeError(error, stackTrace);
        }
      },
    );

    Isolate? isolate;
    final SendPort commandPort;
    try {
      isolate = await Isolate.spawn<_IsolateInitConfig>(
        _isolateEntryPoint,
        _IsolateInitConfig(
          mainSendPort: receivePort.sendPort,
          useFakeEngine: useFakeEngine,
          synthesizer: synthesizer,
        ),
        debugName: 'TupiVoiceSynthesisIsolate',
      );
      commandPort = await readyCompleter.future;
    } catch (_) {
      await subscription.cancel();
      receivePort.close();
      isolate?.kill(priority: Isolate.immediate);
      rethrow;
    }

    instance = VoiceSynthesisIsolate._(
      isolate: isolate,
      receivePort: receivePort,
      subscription: subscription,
      commandPort: commandPort,
      isFake: synthesizer == null && useFakeEngine,
    );
    return instance;
  }

  /// Tokenizes [textTupi] via [IPAConverter.encodeForTtsIds] inside the isolate,
  /// synthesizes audio, and returns a RIFF PCM16 mono 22050 Hz WAV buffer.
  Future<TtsSynthesisResult> synthesizeText({
    required String textTupi,
    SpeechSpeed speed = SpeechSpeed.normal,
    double noiseScale = Rc2VoiceContract.defaultNoiseScale,
    double? lengthScale,
    double noiseW = Rc2VoiceContract.defaultNoiseW,
    String modelVersion = 'rc2',
  }) {
    return _enqueue(
      _IsolateSynthesisCommand(
        id: _nextId++,
        textTupi: textTupi,
        tokenIds: null,
        speedId: speed.id,
        noiseScale: noiseScale,
        lengthScale: lengthScale ?? speed.lengthScale,
        noiseW: noiseW,
        modelVersion: modelVersion,
      ),
    );
  }

  /// Synthesizes an already-constructed [TtsSynthesisRequest] inside the isolate.
  Future<TtsSynthesisResult> synthesizeRequest(TtsSynthesisRequest request) {
    return _enqueue(
      _IsolateSynthesisCommand(
        id: _nextId++,
        textTupi: request.textTupi,
        tokenIds: request.tokenIds,
        speedId: request.speed.id,
        noiseScale: request.noiseScale,
        lengthScale: request.lengthScale,
        noiseW: request.noiseW,
        modelVersion: request.modelVersion,
      ),
    );
  }

  Future<TtsSynthesisResult> _enqueue(_IsolateSynthesisCommand command) {
    if (_disposed) {
      return Future<TtsSynthesisResult>.error(
        const VoiceEngineException('VoiceSynthesisIsolate já foi descartado.'),
      );
    }
    final Completer<TtsSynthesisResult> completer = Completer<TtsSynthesisResult>();
    _pending[command.id] = completer;
    _commandPort.send(command);
    return completer.future;
  }

  void _handleResponse(_IsolateSynthesisResponse response) {
    final Completer<TtsSynthesisResult>? completer = _pending.remove(response.id);
    if (completer == null || completer.isCompleted) return;

    if (response.errorType != null) {
      completer.completeError(_decodeError(response.errorType!, response.errorMessage ?? 'Erro no isolate.'));
      return;
    }

    final Uint8List wavBytes = response.wavBytes!.materialize().asUint8List();
    final SpeechSpeed speed =
        response.speedId == SpeechSpeed.slow.id ? SpeechSpeed.slow : SpeechSpeed.normal;
    completer.complete(
      TtsSynthesisResult(
        wavBytes: wavBytes,
        sampleRate: response.sampleRate,
        duration: Duration(microseconds: response.durationMicros),
        modelVersion: response.modelVersion,
        speed: speed,
        isFake: response.isFake,
        droppedOovSymbols: response.droppedOovSymbols,
        scalesUsed: response.scalesUsed,
      ),
    );
  }

  Exception _decodeError(String type, String message) {
    return switch (type) {
      'VoiceUnavailableException' => VoiceUnavailableException(message),
      'VoiceIntegrityException' => VoiceIntegrityException(message),
      'VoiceContractMismatchException' => VoiceContractMismatchException(message),
      _ => VoiceEngineException(message),
    };
  }

  /// Deterministically stops the isolate, cancels subscriptions, closes ports,
  /// and fails any in-flight synthesis futures without leaking resources.
  Future<void> dispose() async {
    if (_disposed) return;
    _disposed = true;

    final List<Completer<TtsSynthesisResult>> pending = _pending.values.toList();
    _pending.clear();
    for (final Completer<TtsSynthesisResult> completer in pending) {
      if (!completer.isCompleted) {
        completer.completeError(
          const VoiceEngineException('VoiceSynthesisIsolate encerrado.'),
        );
      }
    }

    try {
      _commandPort.send(const _IsolateShutdownCommand());
    } catch (_) {
      // Isolate may already be terminated.
    }

    await _subscription.cancel();
    _receivePort.close();
    _isolate.kill(priority: Isolate.immediate);
  }
}

void _isolateEntryPoint(_IsolateInitConfig config) {
  final ReceivePort commandPort = ReceivePort();
  final IPAConverter converter = IPAConverter();
  config.mainSendPort.send(commandPort.sendPort);

  final VoiceIsolateSynthesizer? synthesizer = config.synthesizer ??
      (config.useFakeEngine ? generateDeterministicFakeWaveform : null);
  final bool isFake = config.synthesizer == null && config.useFakeEngine;

  commandPort.listen((dynamic message) {
    if (message is _IsolateShutdownCommand) {
      commandPort.close();
      return;
    }
    if (message is! _IsolateSynthesisCommand) {
      return;
    }

    try {
      if (synthesizer == null) {
        throw const VoiceUnavailableException(
          'Nenhum engine neural nativo configurado no VoiceSynthesisIsolate.',
        );
      }

      final List<String> droppedOov = detectDroppedOovSymbols(message.textTupi);
      final List<int> inputIds =
          message.tokenIds ?? converter.encodeForTtsIds(message.textTupi);
      final List<double> scalesList = <double>[
        message.noiseScale,
        message.lengthScale,
        message.noiseW,
      ];

      Rc2VoiceContract.validateTokenIds(inputIds);
      Rc2VoiceContract.validateScales(scalesList);

      final Float32List scales = Float32List.fromList(scalesList);
      final Float32List samples = synthesizer(inputIds, inputIds.length, scales);
      final Uint8List wavBytes = WavEncoder.encodePcm16Mono(
        samples,
        sampleRate: Rc2VoiceContract.sampleRate,
        fadeDurationMs: Rc2VoiceContract.fadeDurationMs,
      );
      final Duration duration = WavEncoder.durationForSampleCount(
        samples.length,
        sampleRate: Rc2VoiceContract.sampleRate,
      );

      config.mainSendPort.send(
        _IsolateSynthesisResponse.ok(
          id: message.id,
          wavBytes: TransferableTypedData.fromList(<Uint8List>[wavBytes]),
          sampleRate: Rc2VoiceContract.sampleRate,
          durationMicros: duration.inMicroseconds,
          modelVersion: message.modelVersion,
          speedId: message.speedId,
          isFake: isFake,
          droppedOovSymbols: droppedOov,
          scalesUsed: scalesList,
        ),
      );
    } on VoiceUnavailableException catch (e) {
      config.mainSendPort.send(
        _IsolateSynthesisResponse.error(
          id: message.id,
          errorType: 'VoiceUnavailableException',
          errorMessage: e.message,
        ),
      );
    } on VoiceIntegrityException catch (e) {
      config.mainSendPort.send(
        _IsolateSynthesisResponse.error(
          id: message.id,
          errorType: 'VoiceIntegrityException',
          errorMessage: e.message,
        ),
      );
    } on VoiceContractMismatchException catch (e) {
      config.mainSendPort.send(
        _IsolateSynthesisResponse.error(
          id: message.id,
          errorType: 'VoiceContractMismatchException',
          errorMessage: e.message,
        ),
      );
    } catch (e) {
      config.mainSendPort.send(
        _IsolateSynthesisResponse.error(
          id: message.id,
          errorType: 'VoiceEngineException',
          errorMessage: e.toString(),
        ),
      );
    }
  });
}
