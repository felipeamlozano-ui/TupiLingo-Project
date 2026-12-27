import 'dart:async';

import 'package:audioplayers/audioplayers.dart';
import 'package:flutter/foundation.dart';

import '../../phonology/domain/services/ipa_converter.dart';
import '../delivery/synthesized_audio_cache.dart';
import '../delivery/voice_pack_manager.dart';
import '../delivery/voice_pack_models.dart';
import '../domain/tts_contract.dart';

/// Abstração de saída de áudio para reprodução de bytes WAV sintetizados.
///
/// Permite injeção de fakes determinísticos em testes unitários e garante que
/// a variação de velocidade seja sempre neural (`length_scale`), nunca via
/// `playbackRate` do player.
abstract interface class VoiceAudioOutput {
  Future<void> playBytes(Uint8List wavBytes, {required String utteranceKey});
  Future<void> stop();
  Future<void> dispose();
}

/// Implementação padrão baseada em `package:audioplayers`.
///
/// Usa `BytesSource` e `ReleaseMode.stop` e **nunca** altera `playbackRate`.
class AudioplayersVoiceOutput implements VoiceAudioOutput {
  AudioplayersVoiceOutput({AudioPlayer? player})
      : _player = player ?? AudioPlayer(),
        _ownsPlayer = player == null;

  final AudioPlayer _player;
  final bool _ownsPlayer;
  StreamSubscription<void>? _completeSub;
  Completer<void>? _activeCompleter;
  bool _configured = false;
  bool _disposed = false;
  int _playToken = 0;

  Future<void> _ensureConfigured() async {
    if (_configured || _disposed) return;
    await _player.setReleaseMode(ReleaseMode.stop);
    if (_disposed) return;
    await _completeSub?.cancel();
    _completeSub = _player.onPlayerComplete.listen(
      (_) => _completeActive(),
      onError: (Object error, StackTrace stackTrace) {
        if (kDebugMode) {
          debugPrint(
            '[AudioplayersVoiceOutput] Erro em onPlayerComplete: $error',
          );
        }
        _completeActive();
      },
    );
    _configured = true;
  }

  void _completeActive() {
    final completer = _activeCompleter;
    _activeCompleter = null;
    if (completer != null && !completer.isCompleted) {
      completer.complete();
    }
  }

  @override
  Future<void> playBytes(
    Uint8List wavBytes, {
    required String utteranceKey,
  }) async {
    if (_disposed) return;
    final int token = ++_playToken;
    await _ensureConfigured();
    if (_disposed || token != _playToken) return;

    _completeActive();
    try {
      await _player.stop();
    } catch (_) {}
    if (_disposed || token != _playToken) return;

    final completer = Completer<void>();
    _activeCompleter = completer;

    try {
      await _player.play(BytesSource(wavBytes, mimeType: 'audio/wav'));
    } catch (e) {
      if (_activeCompleter == completer) {
        _activeCompleter = null;
      }
      if (!completer.isCompleted) {
        completer.completeError(e);
      }
      rethrow;
    }

    if (_disposed || token != _playToken) {
      _completeActive();
      return;
    }

    await completer.future;
  }

  @override
  Future<void> stop() async {
    _playToken++;
    _completeActive();
    if (_disposed) return;
    try {
      await _player.stop();
    } catch (_) {}
  }

  @override
  Future<void> dispose() async {
    if (_disposed) return;
    _disposed = true;
    _playToken++;
    _completeActive();
    await _completeSub?.cancel();
    _completeSub = null;
    try {
      await _player.stop();
    } catch (_) {}
    if (_ownsPlayer) {
      try {
        await _player.dispose();
      } catch (_) {}
    }
  }
}

/// Controlador de síntese e reprodução de voz Tupi (RC2) com fila determinística,
/// cache LRU em disco, invalidação por troca de versão e prefetch cancelável.
class TupiSpeechController extends ChangeNotifier {
  TupiSpeechController({
    required this._engine,
    VoicePackManager? packManager,
    this._cache,
    VoiceAudioOutput? audioOutput,
    IPAConverter? ipaConverter,
  })  : _packManager = packManager,
        _audioOutput = audioOutput ?? AudioplayersVoiceOutput(),
        _ipaConverter = ipaConverter ?? IPAConverter(),
        _packStatus = packManager?.currentStatus ??
            const VoicePackStatus(state: VoicePackState.notInstalled) {
    final String? initialVersion = _packStatus.version;
    if (_packStatus.isReady &&
        initialVersion != null &&
        initialVersion.isNotEmpty) {
      _lastReadyVersion = initialVersion;
      _lastModelVersion = initialVersion;
      unawaited(_invalidateOldVersions(initialVersion));
    } else if (_engine.modelVersion.isNotEmpty) {
      _lastModelVersion = _engine.modelVersion;
    }

    final manager = _packManager;
    if (manager != null) {
      _statusSubscription = manager.statusStream.listen(_handlePackStatus);
    }
  }

  final NeuralTtsEngine _engine;
  final VoicePackManager? _packManager;
  final SynthesizedAudioCache? _cache;
  final VoiceAudioOutput _audioOutput;
  final IPAConverter _ipaConverter;

  StreamSubscription<VoicePackStatus>? _statusSubscription;

  bool _isSpeaking = false;
  bool _isSynthesizing = false;
  String? _activeText;
  SpeechSpeed _activeSpeed = SpeechSpeed.normal;
  VoicePackStatus _packStatus;
  String? _lastError;
  int _cacheHits = 0;
  int _synthesisCount = 0;
  String? _lastModelVersion;
  String? _lastReadyVersion;

  static final RegExp _wsRe = RegExp(r'\s+');

  final Map<String, Future<TtsSynthesisResult>> _inFlightSyntheses =
      <String, Future<TtsSynthesisResult>>{};

  int _playbackGeneration = 0;
  int _prefetchGeneration = 0;
  bool _outputInFlight = false;
  bool _isDisposed = false;

  bool get isSpeaking => _isSpeaking;
  bool get isSynthesizing => _isSynthesizing;
  String? get activeText => _activeText;
  SpeechSpeed get activeSpeed => _activeSpeed;
  VoicePackStatus get packStatus => _packStatus;
  String? get lastError => _lastError;
  int get cacheHits => _cacheHits;
  int get synthesisCount => _synthesisCount;
  String? get lastModelVersion => _lastModelVersion;

  bool get isEngineFake => _engine.isFake;
  bool get isPackReady => _packStatus.isReady;

  /// Indica se o modo offline está sem pacote baixado ou sem runtime nativo disponível.
  bool get isOfflineUnavailable {
    if (_engine.isFake) return false;
    if (_packStatus.state == VoicePackState.downloading ||
        _packStatus.state == VoicePackState.verifying) {
      return false;
    }
    if (_packManager != null && !_packStatus.isReady) return true;
    return !_engine.isAvailable;
  }

  /// Normaliza o texto Tupi de forma consistente para chaves de cache e UI.
  static String normalizeText(String raw) {
    return raw.trim().toLowerCase().replaceAll(_wsRe, ' ');
  }

  String _resolveModelVersion() {
    final String? statusVersion = _packStatus.version;
    if (statusVersion != null && statusVersion.isNotEmpty) {
      return statusVersion;
    }
    if (_engine.modelVersion.isNotEmpty) return _engine.modelVersion;
    return 'rc2';
  }

  bool _isCurrentGeneration(int generation) =>
      !_isDisposed && generation == _playbackGeneration;

  bool _canSynthesizeNow() {
    if (_engine.isFake) return true;
    if (_packManager != null && !_packStatus.isReady) return false;
    return _engine.isAvailable && _engine.isReady;
  }

  void _handlePackStatus(VoicePackStatus status) {
    if (_isDisposed) return;
    _packStatus = status;

    if (!status.isReady) {
      _prefetchGeneration++;
    } else {
      final String? statusVersion = status.version;
      if (statusVersion != null &&
          statusVersion.isNotEmpty &&
          statusVersion != _lastReadyVersion) {
        _lastReadyVersion = statusVersion;
        _lastModelVersion = statusVersion;
        unawaited(_invalidateOldVersions(statusVersion));
      }
    }

    _notifySafely();
  }

  Future<void> _invalidateOldVersions(String activeVersion) async {
    final cache = _cache;
    if (cache == null || activeVersion.isEmpty) return;
    try {
      await cache.invalidateOtherVersions(activeVersion);
    } catch (e) {
      if (kDebugMode) {
        debugPrint(
          '[TupiSpeechController] Falha ao invalidar cache antigo: $e',
        );
      }
    }
  }

  Future<void> _safeStopOutput() async {
    try {
      await _audioOutput.stop();
    } catch (e) {
      if (kDebugMode) {
        debugPrint('[TupiSpeechController] Falha ao interromper áudio: $e');
      }
    }
  }

  void _notifySafely() {
    if (!_isDisposed) {
      notifyListeners();
    }
  }

  /// Sintetiza (ou lê do cache LRU) e reproduz [text] na velocidade neural [speed].
  ///
  /// Cada chamada incrementa `_playbackGeneration` e interrompe imediatamente
  /// qualquer reprodução anterior para impedir sobreposição de vozes.
  Future<void> speak(
    String text, {
    SpeechSpeed speed = SpeechSpeed.normal,
  }) async {
    if (_isDisposed) return;
    final String normalized = normalizeText(text);
    if (normalized.isEmpty) return;

    final int generation = ++_playbackGeneration;
    final bool shouldStopPrior = _isSpeaking || _outputInFlight;

    _activeText = text.trim();
    _activeSpeed = speed;
    _lastError = null;
    _isSpeaking = false;
    _isSynthesizing = false;
    _notifySafely();

    if (shouldStopPrior) {
      await _safeStopOutput();
      if (!_isCurrentGeneration(generation)) return;
    }

    if (!_canSynthesizeNow()) {
      _activeText = null;
      _isSpeaking = false;
      _isSynthesizing = false;
      _lastError = _unavailableReasonMessage();
      _notifySafely();
      return;
    }

    final String modelVersion = _resolveModelVersion();
    final String cacheKey = _buildCacheKey(normalized, modelVersion, speed);

    try {
      Uint8List? wavBytes = await _readFromCache(cacheKey);
      if (!_isCurrentGeneration(generation)) return;

      if (wavBytes != null && wavBytes.isNotEmpty) {
        _cacheHits++;
        _lastModelVersion = modelVersion;
      } else {
        _isSynthesizing = true;
        _notifySafely();

        final TtsSynthesisResult result = await _synthesizeAndCache(
          text: text.trim(),
          normalizedText: normalized,
          modelVersion: modelVersion,
          speed: speed,
          cacheKey: cacheKey,
        );
        if (!_isCurrentGeneration(generation)) return;

        wavBytes = result.wavBytes;
        _lastModelVersion = result.modelVersion.isNotEmpty
            ? result.modelVersion
            : modelVersion;
        _isSynthesizing = false;
      }

      if (!_isCurrentGeneration(generation)) return;
      if (wavBytes.isEmpty) {
        _isSpeaking = false;
        _activeText = null;
        _lastError = 'Áudio sintetizado vazio.';
        _notifySafely();
        return;
      }

      _isSpeaking = true;
      _isSynthesizing = false;
      _outputInFlight = true;
      _notifySafely();

      try {
        await _audioOutput.playBytes(wavBytes, utteranceKey: cacheKey);
      } finally {
        if (generation == _playbackGeneration) {
          _outputInFlight = false;
        }
      }

      if (_isCurrentGeneration(generation)) {
        _isSpeaking = false;
        _activeText = null;
        _notifySafely();
      }
    } on VoiceUnavailableException catch (e) {
      if (_isCurrentGeneration(generation)) {
        _isSpeaking = false;
        _isSynthesizing = false;
        _activeText = null;
        _lastError = e.message.isNotEmpty
            ? e.message
            : 'Áudio offline indisponível no momento.';
        _notifySafely();
      }
    } on VoiceEngineException catch (e) {
      if (_isCurrentGeneration(generation)) {
        _isSpeaking = false;
        _isSynthesizing = false;
        _activeText = null;
        _lastError = e.message.isNotEmpty
            ? e.message
            : 'Erro ao sintetizar pronúncia.';
        _notifySafely();
      }
    } catch (e) {
      if (kDebugMode) {
        debugPrint('[TupiSpeechController] Erro inesperado em speak: $e');
      }
      if (_isCurrentGeneration(generation)) {
        _isSpeaking = false;
        _isSynthesizing = false;
        _activeText = null;
        _lastError = 'Não foi possível reproduzir o áudio offline.';
        _notifySafely();
      }
    }
  }

  /// Pré-sintetiza sequencialmente até [maxCount] enunciados em baixa prioridade.
  ///
  /// Cancelável automaticamente por `dispose()` ou quando `packStatus` sai de `ready`.
  Future<void> prefetchNext(
    List<String> texts, {
    int maxCount = 3,
    SpeechSpeed speed = SpeechSpeed.normal,
  }) async {
    if (_isDisposed || maxCount <= 0 || texts.isEmpty) return;
    if (!_canPrefetchNow()) return;

    final int generation = ++_prefetchGeneration;
    final String modelVersion = _resolveModelVersion();
    final Set<String> seen = <String>{};
    int processed = 0;

    for (final String raw in texts) {
      if (_isDisposed || generation != _prefetchGeneration) return;
      if (!_canPrefetchNow()) return;
      if (processed >= maxCount) return;

      final String normalized = normalizeText(raw);
      if (normalized.isEmpty || !seen.add(normalized)) continue;
      processed++;

      final String cacheKey = _buildCacheKey(normalized, modelVersion, speed);
      try {
        final Uint8List? cached = await _readFromCache(cacheKey);
        if (_isDisposed || generation != _prefetchGeneration) return;
        if (!_canPrefetchNow()) return;

        if (cached == null || cached.isEmpty) {
          await _synthesizeAndCache(
            text: raw.trim(),
            normalizedText: normalized,
            modelVersion: modelVersion,
            speed: speed,
            cacheKey: cacheKey,
          );
        }
      } catch (e) {
        if (kDebugMode) {
          debugPrint('[TupiSpeechController] Falha no prefetch: $e');
        }
      }

      // Cede o event loop para manter prioridade baixa em relação à UI.
      await Future<void>.delayed(Duration.zero);
    }
  }

  bool _canPrefetchNow() {
    if (_packManager != null && !_packStatus.isReady) return false;
    if (_engine.isFake) return true;
    return _engine.isAvailable && _engine.isReady;
  }

  String _unavailableReasonMessage() {
    switch (_packStatus.state) {
      case VoicePackState.downloading:
      case VoicePackState.verifying:
        return 'Baixando pacote de voz offline...';
      case VoicePackState.corrupted:
        return 'Pacote de voz corrompido. Baixe novamente.';
      case VoicePackState.error:
        return _packStatus.errorMessage?.isNotEmpty == true
            ? _packStatus.errorMessage!
            : 'Erro ao carregar pacote de voz offline.';
      case VoicePackState.notInstalled:
        return 'Áudio offline indisponível. Pacote de voz não instalado.';
      case VoicePackState.ready:
        return 'Motor de voz offline indisponível neste dispositivo.';
    }
  }

  String _buildCacheKey(
    String normalizedText,
    String modelVersion,
    SpeechSpeed speed,
  ) {
    return SynthesizedAudioCache.buildCacheKey(
      normalizedText,
      modelVersion,
      speed,
    );
  }

  Future<Uint8List?> _readFromCache(String cacheKey) async {
    final cache = _cache;
    if (cache == null) return null;
    try {
      return await cache.get(cacheKey);
    } catch (e) {
      if (kDebugMode) {
        debugPrint('[TupiSpeechController] Erro ao ler cache: $e');
      }
      return null;
    }
  }

  Future<TtsSynthesisResult> _synthesizeAndCache({
    required String text,
    required String normalizedText,
    required String modelVersion,
    required SpeechSpeed speed,
    required String cacheKey,
  }) {
    final Future<TtsSynthesisResult>? existing = _inFlightSyntheses[cacheKey];
    if (existing != null) {
      return existing;
    }

    late final Future<TtsSynthesisResult> future;
    future = _executeSynthesisAndCache(
      text: text,
      normalizedText: normalizedText,
      modelVersion: modelVersion,
      speed: speed,
      cacheKey: cacheKey,
    ).whenComplete(() {
      if (identical(_inFlightSyntheses[cacheKey], future)) {
        _inFlightSyntheses.remove(cacheKey);
      }
    });

    _inFlightSyntheses[cacheKey] = future;
    return future;
  }

  Future<TtsSynthesisResult> _executeSynthesisAndCache({
    required String text,
    required String normalizedText,
    required String modelVersion,
    required SpeechSpeed speed,
    required String cacheKey,
  }) async {
    final List<int> tokenIds = _ipaConverter.encodeForTtsIds(normalizedText);
    final request = TtsSynthesisRequest(
      textTupi: text,
      tokenIds: tokenIds,
      speed: speed,
      noiseScale: Rc2VoiceContract.defaultNoiseScale,
      lengthScale: speed.lengthScale,
      noiseW: Rc2VoiceContract.defaultNoiseW,
      modelVersion: modelVersion,
    );

    final TtsSynthesisResult result = await _engine.synthesize(request);
    if (!_isDisposed) {
      _synthesisCount++;
    }

    final cache = _cache;
    if (!_isDisposed && cache != null && result.wavBytes.isNotEmpty) {
      try {
        await cache.put(
          cacheKey,
          result.wavBytes,
          modelVersion: result.modelVersion.isNotEmpty
              ? result.modelVersion
              : modelVersion,
        );
      } catch (e) {
        if (kDebugMode) {
          debugPrint('[TupiSpeechController] Erro ao gravar cache: $e');
        }
      }
    }

    return result;
  }

  /// Interrompe imediatamente a reprodução atual e cancela qualquer síntese pendente.
  Future<void> stop() async {
    if (_isDisposed) return;
    _playbackGeneration++;
    _outputInFlight = false;
    _isSpeaking = false;
    _isSynthesizing = false;
    _activeText = null;
    _notifySafely();
    await _safeStopOutput();
  }

  @override
  void dispose() {
    if (_isDisposed) return;
    _isDisposed = true;
    _playbackGeneration++;
    _prefetchGeneration++;
    _outputInFlight = false;
    _isSpeaking = false;
    _isSynthesizing = false;
    _activeText = null;
    _inFlightSyntheses.clear();

    final sub = _statusSubscription;
    _statusSubscription = null;
    if (sub != null) {
      unawaited(sub.cancel());
    }
    unawaited(_audioOutput.dispose());
    super.dispose();
  }
}
