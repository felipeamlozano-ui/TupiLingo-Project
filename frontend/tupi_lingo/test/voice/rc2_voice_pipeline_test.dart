import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:crypto/crypto.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:tupi_lingo/features/phonology/domain/services/ipa_converter.dart';
import 'package:tupi_lingo/features/voice/delivery/synthesized_audio_cache.dart';
import 'package:tupi_lingo/features/voice/delivery/voice_pack_manager.dart';
import 'package:tupi_lingo/features/voice/delivery/voice_pack_models.dart';
import 'package:tupi_lingo/features/voice/presentation/tupi_speech_controller.dart';
import 'package:tupi_lingo/features/voice/voice_runtime.dart';

class _RecordingAudioOutput implements VoiceAudioOutput {
  _RecordingAudioOutput({this.playDelay = Duration.zero});

  final Duration playDelay;
  int playCalls = 0;
  int stopCalls = 0;
  int disposeCalls = 0;
  int activePlayers = 0;
  int maxConcurrentPlayers = 0;
  final List<String> playedKeys = <String>[];
  final List<Uint8List> playedBytes = <Uint8List>[];
  Completer<void>? _currentPlayback;

  @override
  Future<void> playBytes(
    Uint8List wavBytes, {
    required String utteranceKey,
  }) async {
    playCalls++;
    playedKeys.add(utteranceKey);
    playedBytes.add(wavBytes);
    activePlayers++;
    if (activePlayers > maxConcurrentPlayers) {
      maxConcurrentPlayers = activePlayers;
    }
    final completer = Completer<void>();
    _currentPlayback = completer;

    if (playDelay > Duration.zero) {
      final timer = Timer(playDelay, () {
        if (!completer.isCompleted) completer.complete();
      });
      await completer.future;
      timer.cancel();
    } else if (!completer.isCompleted) {
      completer.complete();
      await completer.future;
    }

    activePlayers--;
    if (identical(_currentPlayback, completer)) {
      _currentPlayback = null;
    }
  }

  @override
  Future<void> stop() async {
    stopCalls++;
    final completer = _currentPlayback;
    if (completer != null && !completer.isCompleted) {
      completer.complete();
    }
  }

  @override
  Future<void> dispose() async {
    disposeCalls++;
    await stop();
  }
}

class _SpyOnnxNativeBridge implements OnnxNativeBridge {
  _SpyOnnxNativeBridge({this.supported = true});

  final bool supported;
  int loadModelCalls = 0;
  int synthesizeCalls = 0;
  bool disposed = false;

  @override
  bool get isSupported => supported;

  @override
  Future<void> loadModel({
    required String modelPath,
    required int vocabSize,
    required String encodingMode,
    required int sampleRate,
  }) async {
    loadModelCalls++;
  }

  @override
  Future<Float32List> synthesize({
    required List<int> inputIds,
    required int inputLength,
    required Float32List scales,
  }) async {
    synthesizeCalls++;
    return Float32List(2205);
  }

  @override
  Future<void> dispose() async {
    disposed = true;
  }
}

class _CountingFakeEngine extends FakeNeuralTtsEngine {
  _CountingFakeEngine({super.modelVersion = 'rc2-test', this.synthesisDelay = Duration.zero});

  final Duration synthesisDelay;

  @override
  Future<TtsSynthesisResult> synthesize(TtsSynthesisRequest request) async {
    if (synthesisDelay > Duration.zero) {
      await Future<void>.delayed(synthesisDelay);
    }
    return super.synthesize(request);
  }
}

void _expectValidRc2Wav(Uint8List wav) {
  expect(wav.length, greaterThanOrEqualTo(WavEncoder.headerSizeBytes));
  final view = ByteData.sublistView(wav);
  expect(ascii.decode(wav.sublist(0, 4)), 'RIFF');
  expect(view.getUint32(4, Endian.little), wav.length - 8);
  expect(ascii.decode(wav.sublist(8, 12)), 'WAVE');
  expect(ascii.decode(wav.sublist(12, 16)), 'fmt ');
  expect(view.getUint32(16, Endian.little), 16); // PCM subchunk size
  expect(view.getUint16(20, Endian.little), 1); // PCM format
  expect(view.getUint16(22, Endian.little), Rc2VoiceContract.channels); // mono
  expect(view.getUint32(24, Endian.little), Rc2VoiceContract.sampleRate); // 22050 Hz
  expect(view.getUint16(34, Endian.little), Rc2VoiceContract.bitsPerSample); // 16-bit
  expect(ascii.decode(wav.sublist(36, 40)), 'data');
  final dataSize = view.getUint32(40, Endian.little);
  expect(dataSize, wav.length - WavEncoder.headerSizeBytes);
  expect(dataSize.isEven, isTrue);
}

VoicePackManifest _buildManifest({
  String version = 'rc2-v1',
  String variantId = 'mixed_int8',
  String filename = 'tupi_rc2_mixed_int8.onnx',
  String downloadUrl = 'https://example.invalid/tupi_rc2_mixed_int8.onnx',
  required String sha256Hex,
  int sizeBytes = 1024,
}) {
  return VoicePackManifest(
    version: version,
    vocabSize: Rc2VoiceContract.vocabSize,
    encodingMode: Rc2VoiceContract.encodingMode,
    addBlank: Rc2VoiceContract.addBlank,
    sampleRate: Rc2VoiceContract.sampleRate,
    inference: const InferenceDefaults(),
    variants: <VoiceVariant>[
      VoiceVariant(
        id: variantId,
        filename: filename,
        downloadUrl: downloadUrl,
        sha256: sha256Hex,
        sizeBytes: sizeBytes,
        isDefault: true,
        readyForDownload: true,
      ),
    ],
  );
}

void main() {
  late Directory tempDir;

  setUp(() async {
    tempDir = await Directory.systemTemp.createTemp('tupilingo_rc2_qa_');
  });

  tearDown(() async {
    if (await tempDir.exists()) {
      await tempDir.delete(recursive: true);
    }
  });

  test('1. E2E isolate synthesis produces valid WAV (clamp/NaN/fade 5ms) and caches hits', () async {
    const text = 'Kurumĩ oka pupé o-ikó.';
    final converter = IPAConverter();
    final ids = converter.encodeForTtsIds(text);
    expect(ids.first, Rc2VoiceContract.bosId);
    expect(ids.last, Rc2VoiceContract.eosId);
    expect(ids.contains(Rc2VoiceContract.spaceId), isTrue);

    // Isolate E2E synthesis off the main thread.
    final isolate = await VoiceSynthesisIsolate.spawn(useFakeEngine: true);
    try {
      final result = await isolate.synthesizeText(
        textTupi: text,
        speed: SpeechSpeed.normal,
        modelVersion: 'rc2-iso',
      );
      expect(result.isFake, isTrue);
      expect(result.sampleRate, Rc2VoiceContract.sampleRate);
      expect(result.droppedOovSymbols, isEmpty);
      _expectValidRc2Wav(result.wavBytes);
    } finally {
      await isolate.dispose();
    }

    // WavEncoder safety: NaN/Inf -> 0, clamp [-1, 1], linear 5ms anti-click fade.
    const fadeSamples = 110; // round(22050 * 5 / 1000)
    final samples = Float32List(1000);
    for (int i = 0; i < samples.length; i++) {
      samples[i] = 2.5; // triggers clamp to +1.0
    }
    samples[500] = double.nan;
    samples[501] = double.infinity;
    samples[502] = double.negativeInfinity;
    samples[503] = -3.0; // triggers clamp to -1.0

    final encoded = WavEncoder.encodePcm16Mono(samples);
    _expectValidRc2Wav(encoded);
    final pcm = ByteData.sublistView(encoded, WavEncoder.headerSizeBytes);

    int sampleAt(int i) => pcm.getInt16(i * 2, Endian.little);
    // Fade-in starts at 0 and ramps up strictly.
    expect(sampleAt(0), 0);
    expect(sampleAt(fadeSamples ~/ 2), greaterThan(0));
    expect(sampleAt(fadeSamples ~/ 2), lessThan(32767));
    expect(sampleAt(fadeSamples), 32767); // clamped +1.0
    // Non-finite samples zeroed; negative overflow clamped to -32767.
    expect(sampleAt(500), 0);
    expect(sampleAt(501), 0);
    expect(sampleAt(502), 0);
    expect(sampleAt(503), -32767);
    // Fade-out ends at 0.
    expect(sampleAt(samples.length - 1), 0);
    expect(sampleAt(samples.length - 1 - (fadeSamples ~/ 2)), greaterThan(0));
    expect(sampleAt(samples.length - 1 - (fadeSamples ~/ 2)), lessThan(32767));

    // Cache hit verification: 2nd speak() performs 0 re-syntheses.
    final engine = _CountingFakeEngine(modelVersion: 'rc2-v1');
    final cache = SynthesizedAudioCache(baseDir: tempDir);
    final output = _RecordingAudioOutput();
    final controller = TupiSpeechController(
      engine: engine,
      cache: cache,
      audioOutput: output,
    );
    try {
      await controller.speak(text, speed: SpeechSpeed.normal);
      expect(engine.synthesizeCallCount, 1);
      expect(controller.synthesisCount, 1);
      expect(controller.cacheHits, 0);

      await controller.speak(text, speed: SpeechSpeed.normal);
      expect(engine.synthesizeCallCount, 1);
      expect(controller.synthesisCount, 1);
      expect(controller.cacheHits, 1);
      expect(output.playCalls, 2);
      _expectValidRc2Wav(output.playedBytes.last);
    } finally {
      controller.dispose();
      await engine.dispose();
    }
  });

  test('2. Normal (1.0) vs Slow (1.25) use distinct cache keys, exact scales, and longer duration', () async {
    const text = "Mani'oka";
    final normalKey = SynthesizedAudioCache.buildCacheKey(text, 'rc2-v1', SpeechSpeed.normal);
    final slowKey = SynthesizedAudioCache.buildCacheKey(text, 'rc2-v1', SpeechSpeed.slow);
    expect(normalKey, isNot(equals(slowKey)));

    final engine = _CountingFakeEngine(modelVersion: 'rc2-v1');
    final converter = IPAConverter();
    final ids = converter.encodeForTtsIds(text);

    final normalRes = await engine.synthesize(
      TtsSynthesisRequest(textTupi: text, tokenIds: ids, speed: SpeechSpeed.normal),
    );
    final normalScales = Float32List.fromList(engine.lastScales!);

    final slowRes = await engine.synthesize(
      TtsSynthesisRequest(textTupi: text, tokenIds: ids, speed: SpeechSpeed.slow),
    );
    final slowScales = Float32List.fromList(engine.lastScales!);

    expect(normalScales.length, 3);
    expect(normalScales[0], closeTo(0.45, 1e-6));
    expect(normalScales[1], closeTo(1.0, 1e-6));
    expect(normalScales[2], closeTo(0.6, 1e-6));

    expect(slowScales.length, 3);
    expect(slowScales[0], closeTo(0.45, 1e-6));
    expect(slowScales[1], closeTo(1.25, 1e-6));
    expect(slowScales[2], closeTo(0.6, 1e-6));

    expect(slowRes.duration, greaterThan(normalRes.duration));
    expect(slowRes.wavBytes.length, greaterThan(normalRes.wavBytes.length));
    await engine.dispose();
  });

  test('3. SHA-256 mismatch blocks load, cleans .part, stays corrupted; path traversal rejected', () async {
    final goodPayload = Uint8List.fromList(List<int>.generate(256, (i) => i));
    final badPayload = Uint8List.fromList(List<int>.generate(256, (i) => 255 - i));
    final expectedSha = sha256.convert(goodPayload).toString();

    final mockClient = MockClient.streaming((request, bodyStream) async {
      return http.StreamedResponse(Stream<List<int>>.value(badPayload), 200);
    });
    final manager = VoicePackManager(baseDir: tempDir, httpClient: mockClient);
    final manifest = _buildManifest(sha256Hex: expectedSha, sizeBytes: goodPayload.length);

    final status = await manager.downloadAndVerify(manifest);
    expect(status.state, VoicePackState.corrupted);
    expect(status.isReady, isFalse);

    final versionDir = Directory(
      '${tempDir.path}${Platform.pathSeparator}voice_packs${Platform.pathSeparator}rc2-v1${Platform.pathSeparator}mixed_int8',
    );
    expect(File('${versionDir.path}${Platform.pathSeparator}tupi_rc2_mixed_int8.onnx').existsSync(), isFalse);
    expect(File('${versionDir.path}${Platform.pathSeparator}tupi_rc2_mixed_int8.onnx.part').existsSync(), isFalse);

    // OnnxNeuralTtsEngine also blocks loading when SHA-256 mismatches.
    final tamperedFile = File('${tempDir.path}${Platform.pathSeparator}tampered.onnx');
    await tamperedFile.writeAsBytes(badPayload);
    final bridge = _SpyOnnxNativeBridge(supported: true);
    final onnxEngine = OnnxNeuralTtsEngine(bridge: bridge);
    await expectLater(
      onnxEngine.loadModel(
        modelPath: tamperedFile.path,
        expectedSha256: expectedSha,
        modelVersion: 'rc2-v1',
      ),
      throwsA(isA<VoiceIntegrityException>()),
    );
    expect(onnxEngine.isReady, isFalse);
    expect(bridge.loadModelCalls, 0);
    await onnxEngine.dispose();

    // Path traversal rejection in version / variant / filename.
    for (final bad in <String>['..', '../rc1', 'a/b', r'a\b', 'C:evil', '']) {
      expect(() => VoicePackManager.validateSafeSegment(bad, 'field'), throwsArgumentError);
    }

    final badVersionStatus = await manager.loadManifestAndCheckLocal(
      _buildManifest(version: '../escape', sha256Hex: expectedSha),
    );
    expect(badVersionStatus.state, VoicePackState.error);
    expect(badVersionStatus.isReady, isFalse);

    final badFilenameStatus = await manager.loadManifestAndCheckLocal(
      _buildManifest(filename: '../../etc/passwd', sha256Hex: expectedSha),
    );
    expect(badFilenameStatus.state, VoicePackState.error);
    expect(badFilenameStatus.isReady, isFalse);

    manager.dispose();
  });

  test('4. Stress: 10 rapid speak() clicks in 100 ms cause no overlap, no error, clean dispose', () async {
    final engine = _CountingFakeEngine(
      modelVersion: 'rc2-stress',
      synthesisDelay: const Duration(milliseconds: 5),
    );
    final cache = SynthesizedAudioCache(baseDir: tempDir);
    final output = _RecordingAudioOutput(playDelay: const Duration(milliseconds: 40));
    final controller = TupiSpeechController(
      engine: engine,
      cache: cache,
      audioOutput: output,
    );

    final futures = <Future<void>>[];
    for (int i = 0; i < 10; i++) {
      futures.add(
        controller.speak(
          i.isEven ? 'Kurumĩ oka' : "Mani'oka",
          speed: i.isEven ? SpeechSpeed.normal : SpeechSpeed.slow,
        ),
      );
      await Future<void>.delayed(const Duration(milliseconds: 10));
    }

    await Future.wait(futures);
    expect(output.maxConcurrentPlayers, lessThanOrEqualTo(1));
    expect(output.activePlayers, 0);
    expect(controller.isSpeaking, isFalse);
    expect(controller.isSynthesizing, isFalse);
    expect(controller.lastError, isNull);

    int notificationsAfterDispose = 0;
    controller.addListener(() => notificationsAfterDispose++);
    controller.dispose();
    await controller.speak('Oka'); // must be ignored cleanly
    expect(notificationsAfterDispose, 0);
    expect(output.disposeCalls, 1);
    await engine.dispose();
  });

  test('5. Offline fallback, RC1->RC2 cache invalidation, and LRU byte-cap eviction', () async {
    // 5a. Offline fallback with UnavailableNeuralTtsEngine and no pack downloaded.
    final unavailableEngine = UnavailableNeuralTtsEngine();
    final packManager = VoicePackManager(baseDir: tempDir);
    final offlineOutput = _RecordingAudioOutput();
    final offlineController = TupiSpeechController(
      engine: unavailableEngine,
      packManager: packManager,
      audioOutput: offlineOutput,
    );

    expect(offlineController.isOfflineUnavailable, isTrue);
    await offlineController.speak('Kurumĩ'); // must not throw
    expect(offlineController.isSpeaking, isFalse);
    expect(offlineController.lastError, isNotNull);
    expect(offlineOutput.playCalls, 0);
    offlineController.dispose();

    // 5b. Version switch RC1 -> RC2 invalidates old cache entries.
    final cache = SynthesizedAudioCache(baseDir: tempDir, maxBytes: 1024 * 1024);
    final rc1Key = SynthesizedAudioCache.buildCacheKey('Kurumĩ', 'rc1', SpeechSpeed.normal);
    final rc2Key = SynthesizedAudioCache.buildCacheKey('Kurumĩ', 'rc2', SpeechSpeed.normal);
    await cache.put(rc1Key, Uint8List.fromList(List<int>.filled(100, 1)), modelVersion: 'rc1');
    await cache.put(rc2Key, Uint8List.fromList(List<int>.filled(100, 2)), modelVersion: 'rc2');
    final removedCount = await cache.invalidateOtherVersions('rc2');
    expect(removedCount, 1);
    expect(await cache.get(rc1Key), isNull);
    expect(await cache.get(rc2Key), isNotNull);

    // 5c. LRU eviction respects maxBytes cap and preserves most recently accessed key.
    final lruCache = SynthesizedAudioCache(baseDir: tempDir, maxBytes: 250);
    await lruCache.clear();
    final k1 = SynthesizedAudioCache.buildCacheKey('a', 'rc2', SpeechSpeed.normal);
    final k2 = SynthesizedAudioCache.buildCacheKey('b', 'rc2', SpeechSpeed.normal);
    final k3 = SynthesizedAudioCache.buildCacheKey('c', 'rc2', SpeechSpeed.normal);
    await lruCache.put(k1, Uint8List(100), modelVersion: 'rc2');
    await lruCache.put(k2, Uint8List(100), modelVersion: 'rc2');
    // Touch k1 so k2 becomes the least recently used entry.
    expect(await lruCache.get(k1), isNotNull);
    await lruCache.put(k3, Uint8List(100), modelVersion: 'rc2');

    expect(lruCache.currentSizeBytes, lessThanOrEqualTo(250));
    expect(await lruCache.get(k2), isNull);
    expect(await lruCache.get(k1), isNotNull);
    expect(await lruCache.get(k3), isNotNull);

    packManager.dispose();
  });

  test('6. All 65 g2p_golden_cases.json pass FakeNeuralTtsEngine with 0 OOV and valid tensors', () async {
    final fixture = File('test/fixtures/g2p_golden_cases.json');
    expect(fixture.existsSync(), isTrue);
    final payload = jsonDecode(fixture.readAsStringSync()) as Map<String, dynamic>;
    final cases = payload['cases'] as List<dynamic>;
    expect(cases.length, 65);

    final converter = IPAConverter();
    final engine = _CountingFakeEngine(modelVersion: 'rc2-golden');

    for (final raw in cases) {
      final c = raw as Map<String, dynamic>;
      final id = c['id'] as String;
      final text = c['text_tupi'] as String;
      final expectedIds = (c['expected_ids_bos_eos_nopad'] as List<dynamic>).cast<int>();

      final actualIds = converter.encodeForTtsIds(text);
      expect(actualIds, expectedIds, reason: 'ID mismatch on $id ($text)');

      final result = await engine.synthesize(
        TtsSynthesisRequest(textTupi: text, tokenIds: actualIds, speed: SpeechSpeed.normal),
      );

      expect(engine.lastInputIds, expectedIds, reason: 'input_ids mismatch on $id');
      expect(engine.lastInputIds!.first, Rc2VoiceContract.bosId, reason: 'BOS missing on $id');
      expect(engine.lastInputIds!.last, Rc2VoiceContract.eosId, reason: 'EOS missing on $id');
      expect(engine.lastInputLength, expectedIds.length, reason: 'input_lengths mismatch on $id');
      expect(engine.lastScales!.length, 3, reason: 'scales length mismatch on $id');
      expect(engine.lastScales![0], closeTo(0.45, 1e-6));
      expect(engine.lastScales![1], closeTo(1.0, 1e-6));
      expect(engine.lastScales![2], closeTo(0.6, 1e-6));
      expect(result.droppedOovSymbols, isEmpty, reason: 'Unexpected OOV on $id ($text)');

      if (text.trim().split(RegExp(r'\s+')).length >= 2) {
        expect(
          engine.lastInputIds!.contains(Rc2VoiceContract.spaceId),
          isTrue,
          reason: 'Missing space ID 3 on multi-word case $id ($text)',
        );
      }
    }

    expect(engine.synthesizeCallCount, 65);
    await engine.dispose();
  });

  test('7. Lesson prefetch warms up to 3 utterances sequentially and skips when offline', () async {
    final engine = _CountingFakeEngine(modelVersion: 'rc2-prefetch');
    final cache = SynthesizedAudioCache(baseDir: tempDir);
    final output = _RecordingAudioOutput();
    final controller = TupiSpeechController(
      engine: engine,
      cache: cache,
      audioOutput: output,
    );

    const utterances = <String>['Kurumĩ', "Mani'oka", 'Oka pupé', 'Jaguara'];
    await controller.prefetchNext(utterances, maxCount: 3);
    expect(engine.synthesizeCallCount, 3);
    expect(output.playCalls, 0);

    // Speaking any of the 3 prefetched utterances must hit cache with 0 re-syntheses.
    for (final text in utterances.take(3)) {
      await controller.speak(text);
    }
    expect(engine.synthesizeCallCount, 3);
    expect(controller.cacheHits, 3);

    controller.dispose();
    await engine.dispose();

    // Non-fake unavailable engine skips prefetch cleanly.
    final offlineEngine = UnavailableNeuralTtsEngine();
    final offlineOutput = _RecordingAudioOutput();
    final offlineController = TupiSpeechController(
      engine: offlineEngine,
      audioOutput: offlineOutput,
    );
    await offlineController.prefetchNext(utterances, maxCount: 3);
    expect(offlineController.synthesisCount, 0);
    expect(offlineOutput.playCalls, 0);
    offlineController.dispose();
  });

  test('8. Contract 5b/5c: .onnx vs bundle_* fields, reject duplicate url, parse gate/metrics', () {
    final onnxSha = 'a' * 64;
    final bundleSha = 'b' * 64;
    final json = <String, dynamic>{
      'version': 'rc2-final',
      'vocab_size': Rc2VoiceContract.vocabSize,
      'encoding_mode': Rc2VoiceContract.encodingMode,
      'add_blank': false,
      'sample_rate': Rc2VoiceContract.sampleRate,
      'inference': <String, dynamic>{
        'noise_scale': 0.45,
        'length_scale': 1.0,
        'slow_length_scale': 1.25,
        'noise_w': 0.6,
        'scales_order': <String>['noise_scale', 'length_scale', 'noise_w'],
      },
      'variants': <Map<String, dynamic>>[
        <String, dynamic>{
          'id': 'mixed_int8',
          'filename': 'tupi_rc2_mixed_int8.onnx',
          'download_url': 'https://cdn.example.invalid/tupi_rc2_mixed_int8.onnx',
          'sha256': onnxSha,
          'size_bytes': 21000000,
          'bundle_filename': 'rc2_voice_pack_mixed_int8.zip',
          'bundle_url': 'https://cdn.example.invalid/rc2_voice_pack_mixed_int8.zip',
          'bundle_sha256': bundleSha,
          'bundle_size_bytes': 19500000,
          'is_default': true,
          'ready_for_download': true,
          'gate_status': 'PASS',
          'sfm_vs_fp32_ratio': 1.08,
          'gate_passed': true,
          'metrics': <String, dynamic>{'mean_sfm_3_8k': 0.112, 'nan_cnt': 0},
        },
      ],
    };

    final manifest = VoicePackManifest.fromJson(json);
    manifest.validateContract();
    final v = manifest.selectVariant()!;
    expect(v.filename, 'tupi_rc2_mixed_int8.onnx');
    expect(v.sha256, onnxSha);
    expect(v.sizeBytes, 21000000);
    expect(v.bundleFilename, 'rc2_voice_pack_mixed_int8.zip');
    expect(v.bundleSha256, bundleSha);
    expect(v.bundleSizeBytes, 19500000);
    expect(v.gateStatus, 'PASS');
    expect(v.sfmVsFp32Ratio, closeTo(1.08, 1e-6));
    expect(v.gatePassed, isTrue);
    expect(v.metrics?['mean_sfm_3_8k'], closeTo(0.112, 1e-6));

    // Reject duplicate 'url' field.
    final withDupUrl = Map<String, dynamic>.from(json);
    withDupUrl['variants'] = <Map<String, dynamic>>[
      <String, dynamic>{
        ...(json['variants'] as List<Map<String, dynamic>>).first,
        'url': 'https://cdn.example.invalid/dup.zip',
      },
    ];
    expect(() => VoicePackManifest.fromJson(withDupUrl), throwsFormatException);

    // Reject non-.onnx download_url.
    final withZipDownloadUrl = Map<String, dynamic>.from(json);
    withZipDownloadUrl['variants'] = <Map<String, dynamic>>[
      <String, dynamic>{
        ...(json['variants'] as List<Map<String, dynamic>>).first,
        'download_url': 'https://cdn.example.invalid/rc2_voice_pack_mixed_int8.zip',
      },
    ];
    expect(() => VoicePackManifest.fromJson(withZipDownloadUrl), throwsFormatException);

    // Reject invalid gate_status.
    final withBadGate = Map<String, dynamic>.from(json);
    withBadGate['variants'] = <Map<String, dynamic>>[
      <String, dynamic>{
        ...(json['variants'] as List<Map<String, dynamic>>).first,
        'gate_status': 'UNKNOWN',
      },
    ];
    expect(() => VoicePackManifest.fromJson(withBadGate), throwsFormatException);

    // Reject drifted inference default.
    const badInference = InferenceDefaults(noiseScale: 0.9);
    expect(() => badInference.validateContract(), throwsFormatException);
  });

  test('9. SynthesizedAudioCache concurrency + orphan .wav and .tmp sweep', () async {
    final cacheDir = Directory('${tempDir.path}${Platform.pathSeparator}audio_cache');
    await cacheDir.create(recursive: true);
    final orphanWav = File('${cacheDir.path}${Platform.pathSeparator}orphan_key.wav');
    final orphanTmp = File('${cacheDir.path}${Platform.pathSeparator}stale.wav.tmp');
    await orphanWav.writeAsBytes(Uint8List(64));
    await orphanTmp.writeAsBytes(Uint8List(32));

    final cache = SynthesizedAudioCache(baseDir: tempDir, maxBytes: 1024 * 1024);
    await cache.ensureInitialized();
    expect(orphanWav.existsSync(), isFalse);
    expect(orphanTmp.existsSync(), isFalse);

    // Run speak(), prefetchNext(), and invalidateOtherVersions() concurrently.
    final engine = _CountingFakeEngine(
      modelVersion: 'rc2-conc',
      synthesisDelay: const Duration(milliseconds: 5),
    );
    final output = _RecordingAudioOutput();
    final controller = TupiSpeechController(
      engine: engine,
      cache: cache,
      audioOutput: output,
    );

    final oldKey = SynthesizedAudioCache.buildCacheKey('antigo', 'rc1', SpeechSpeed.normal);
    await cache.put(oldKey, Uint8List(80), modelVersion: 'rc1');

    await Future.wait(<Future<void>>[
      controller.speak('Kurumĩ'),
      controller.prefetchNext(<String>['Oka', "Mani'oka", 'Jaguara'], maxCount: 3),
      cache.invalidateOtherVersions('rc2-conc'),
    ]);

    expect(await cache.get(oldKey), isNull);
    expect(controller.lastError, isNull);

    controller.dispose();
    await engine.dispose();
  });

  test('10. VoicePackManager: dedup concurrent downloads, ready_for_download, https enforcement, HTTP stream drain, orphan .part cleanup', () async {
    final payload = Uint8List.fromList(List<int>.generate(512, (i) => i % 256));
    final expectedSha = sha256.convert(payload).toString();
    int httpRequests = 0;

    final dedupClient = MockClient.streaming((request, bodyStream) async {
      httpRequests++;
      final controller = StreamController<List<int>>();
      Timer(const Duration(milliseconds: 20), () {
        controller.add(payload);
        controller.close();
      });
      return http.StreamedResponse(controller.stream, 200, contentLength: payload.length);
    });
    final manager = VoicePackManager(baseDir: tempDir, httpClient: dedupClient);
    final manifest = _buildManifest(
      downloadUrl: 'https://example.invalid/tupi_rc2_mixed_int8.onnx',
      sha256Hex: expectedSha,
      sizeBytes: payload.length,
    );

    // Parallel downloads for the same (version, variant.id) share a single HTTP request.
    final results = await Future.wait(<Future<VoicePackStatus>>[
      manager.downloadAndVerify(manifest),
      manager.downloadAndVerify(manifest),
    ]);
    expect(httpRequests, 1);
    expect(results[0].state, VoicePackState.ready);
    expect(results[1].state, VoicePackState.ready);

    // Block ready_for_download == false.
    final notReadyManifest = VoicePackManifest(
      version: 'rc2-pending',
      vocabSize: Rc2VoiceContract.vocabSize,
      encodingMode: Rc2VoiceContract.encodingMode,
      addBlank: false,
      sampleRate: Rc2VoiceContract.sampleRate,
      inference: const InferenceDefaults(),
      variants: <VoiceVariant>[
        VoiceVariant(
          id: 'mixed_int8',
          filename: 'tupi_rc2_mixed_int8.onnx',
          downloadUrl: 'https://example.invalid/model.onnx',
          sha256: expectedSha,
          sizeBytes: payload.length,
          isDefault: true,
          readyForDownload: false,
        ),
      ],
    );
    final notReadyStatus = await manager.downloadAndVerify(notReadyManifest);
    expect(notReadyStatus.state, VoicePackState.error);
    expect(notReadyStatus.isReady, isFalse);

    // Reject insecure http:// by default.
    final insecureManifest = _buildManifest(
      version: 'rc2-http',
      downloadUrl: 'http://example.invalid/model.onnx',
      sha256Hex: expectedSha,
      sizeBytes: payload.length,
    );
    final blockedHttpStatus = await manager.downloadAndVerify(insecureManifest);
    expect(blockedHttpStatus.state, VoicePackState.error);
    expect(blockedHttpStatus.errorMessage?.toLowerCase(), contains('https'));

    // Explicit test opt-in allows http://.
    final httpAllowedClient = MockClient.streaming((request, bodyStream) async {
      return http.StreamedResponse(Stream<List<int>>.value(payload), 200, contentLength: payload.length);
    });
    final testHttpManager = VoicePackManager(
      baseDir: tempDir,
      httpClient: httpAllowedClient,
      allowInsecureHttpForTesting: true,
    );
    final allowedStatus = await testHttpManager.downloadAndVerify(insecureManifest);
    expect(allowedStatus.state, VoicePackState.ready);
    testHttpManager.dispose();

    // HTTP 500 cancels/drains response stream without leaking.
    bool streamCancelledOrDrained = false;
    final errorClient = MockClient.streaming((request, bodyStream) async {
      final stream = Stream<List<int>>.fromIterable(<List<int>>[
        <int>[1, 2, 3],
      ]).doOnCancel(() {
        streamCancelledOrDrained = true;
      });
      return http.StreamedResponse(
        stream.handleError((_) {}),
        500,
      );
    });
    final errorManager = VoicePackManager(baseDir: tempDir, httpClient: errorClient);
    final errManifest = _buildManifest(
      version: 'rc2-500',
      downloadUrl: 'https://example.invalid/fail.onnx',
      sha256Hex: expectedSha,
      sizeBytes: payload.length,
    );
    final errStatus = await errorManager.downloadAndVerify(errManifest);
    expect(errStatus.state, VoicePackState.error);
    expect(streamCancelledOrDrained, isTrue);
    errorManager.dispose();

    // Orphan .part cleanup.
    final orphanDir = Directory(
      '${tempDir.path}${Platform.pathSeparator}voice_packs${Platform.pathSeparator}rc1-old${Platform.pathSeparator}mixed_int8',
    );
    await orphanDir.create(recursive: true);
    final orphanPart = File('${orphanDir.path}${Platform.pathSeparator}old.onnx.part');
    await orphanPart.writeAsBytes(Uint8List(128));
    final cleaned = await manager.cleanupOrphanPartFiles();
    expect(cleaned, greaterThanOrEqualTo(1));
    expect(orphanPart.existsSync(), isFalse);

    manager.dispose();
  });

  test('11. OnnxNeuralTtsEngine verifies SHA-256 in isolate before bridge.loadModel and encodes WAV off UI thread', () async {
    final modelBytes = Uint8List.fromList(List<int>.generate(256, (i) => i));
    final modelFile = File('${tempDir.path}${Platform.pathSeparator}valid.onnx');
    await modelFile.writeAsBytes(modelBytes);

    final isolateSha = await computeFileSha256InIsolate(modelFile.path);
    expect(isolateSha, sha256.convert(modelBytes).toString().toLowerCase());

    final bridge = _SpyOnnxNativeBridge(supported: true);
    final engine = OnnxNeuralTtsEngine(bridge: bridge);

    // Bad hash rejected before bridge.loadModel.
    await expectLater(
      engine.loadModel(
        modelPath: modelFile.path,
        expectedSha256: '0' * 64,
        modelVersion: 'rc2-v1',
      ),
      throwsA(isA<VoiceIntegrityException>()),
    );
    expect(bridge.loadModelCalls, 0);

    // Valid hash loads and synthesizes valid WAV.
    await engine.loadModel(
      modelPath: modelFile.path,
      expectedSha256: isolateSha,
      modelVersion: 'rc2-v1',
    );
    expect(bridge.loadModelCalls, 1);
    expect(engine.isReady, isTrue);

    final ids = IPAConverter().encodeForTtsIds('Kurumĩ');
    final res = await engine.synthesize(
      TtsSynthesisRequest(textTupi: 'Kurumĩ', tokenIds: ids, speed: SpeechSpeed.normal),
    );
    expect(bridge.synthesizeCalls, 1);
    expect(res.isFake, isFalse);
    _expectValidRc2Wav(res.wavBytes);

    await engine.dispose();
    expect(bridge.disposed, isTrue);
  });

  test('12. TupiSpeechController deduplicates in-flight synthesis between speak() and prefetchNext()', () async {
    final engine = _CountingFakeEngine(
      modelVersion: 'rc2-dedup',
      synthesisDelay: const Duration(milliseconds: 50),
    );
    final cache = SynthesizedAudioCache(baseDir: tempDir);
    final output = _RecordingAudioOutput();
    final controller = TupiSpeechController(
      engine: engine,
      cache: cache,
      audioOutput: output,
    );

    await Future.wait(<Future<void>>[
      controller.speak('Kurumĩ oka'),
      controller.prefetchNext(<String>['Kurumĩ oka'], maxCount: 1),
    ]);

    expect(engine.synthesizeCallCount, 1);
    expect(controller.synthesisCount, 1);
    expect(output.playCalls, 1);

    controller.dispose();
    await engine.dispose();
  });

  test('13. SynthesizedAudioCache resets _initFuture on transient I/O error and recovers on retry', () async {
    // Aponta baseDir para um arquivo regular, forçando falha de I/O ao criar diretório de cache.
    final blockerPath = '${tempDir.path}${Platform.pathSeparator}io_blocker';
    final blockerFile = File(blockerPath);
    await blockerFile.writeAsString('not a directory');

    final cache = SynthesizedAudioCache(baseDir: Directory(blockerPath));
    await expectLater(cache.ensureInitialized(), throwsA(isA<FileSystemException>()));

    // Remove o bloqueio e valida que a próxima chamada reinicializa com sucesso.
    await blockerFile.delete();
    await cache.ensureInitialized();

    final key = SynthesizedAudioCache.buildCacheKey(
      'aba',
      'rc2-retry',
      SpeechSpeed.normal,
    );
    final wav = WavEncoder.encodePcm16Mono(Float32List(256));
    await cache.put(key, wav, modelVersion: 'rc2-retry');
    expect(await cache.get(key), equals(wav));
  });

  test('14. VoiceVariant parses bundle_url separately from .onnx download_url and FlutterOnnxRuntimeBridge exposes contract', () async {
    final manifestJson = <String, dynamic>{
      'version': 'rc2-ep500',
      'vocab_size': Rc2VoiceContract.vocabSize,
      'encoding_mode': Rc2VoiceContract.encodingMode,
      'add_blank': false,
      'sample_rate': Rc2VoiceContract.sampleRate,
      'inference': <String, dynamic>{
        'noise_scale': Rc2VoiceContract.defaultNoiseScale,
        'length_scale': Rc2VoiceContract.defaultLengthScale,
        'slow_length_scale': Rc2VoiceContract.slowLengthScale,
        'noise_w': Rc2VoiceContract.defaultNoiseW,
        'scales_order': Rc2VoiceContract.scalesOrder,
      },
      'variants': <Map<String, dynamic>>[
        <String, dynamic>{
          'id': 'mixed_int8',
          'filename': 'tupi_rc2_mixed_int8.onnx',
          'download_url': 'https://cdn.example.com/tupi_rc2_mixed_int8.onnx',
          'bundle_filename': 'rc2_voice_pack_mixed_int8.zip',
          'bundle_url': 'https://cdn.example.com/rc2_voice_pack_mixed_int8.zip',
          'bundle_sha256': 'b' * 64,
          'bundle_size_bytes': 2048,
          'sha256': 'a' * 64,
          'size_bytes': 1024,
          'is_default': true,
          'ready_for_download': true,
          'gate_status': 'PASS',
          'gate_passed': true,
        },
      ],
    };

    final manifest = VoicePackManifest.fromJson(manifestJson);
    final variant = manifest.selectVariant()!;
    expect(variant.downloadUrl.endsWith('.onnx'), isTrue);
    expect(variant.downloadUrl.endsWith(variant.filename), isTrue);
    expect(variant.bundleUrl, 'https://cdn.example.com/rc2_voice_pack_mixed_int8.zip');
    expect(variant.toJson()['bundle_url'], 'https://cdn.example.com/rc2_voice_pack_mixed_int8.zip');

    // Confirma bridge real plugado (não-web), sem sessão aberta e com dispose() determinístico.
    final bridge = FlutterOnnxRuntimeBridge();
    expect(bridge.isSupported, isTrue);
    expect(bridge.hasOpenSession, isFalse);
    await expectLater(
      bridge.synthesize(
        inputIds: const <int>[1, 4, 2],
        inputLength: 3,
        scales: Float32List.fromList(<double>[0.45, 1.0, 0.6]),
      ),
      throwsA(isA<VoiceUnavailableException>()),
    );
    await bridge.dispose();
    expect(bridge.isSupported, isFalse);
  });

  test('15. VoicePackManager blocks !manifest.readyForDownload and aborts/cleans .part on stream byte overflow', () async {
    var httpCalled = false;
    final notReadyClient = MockClient.streaming((req, body) async {
      httpCalled = true;
      return http.StreamedResponse(Stream<List<int>>.value(<int>[1, 2, 3]), 200);
    });
    final mgrNotReady = VoicePackManager(baseDir: tempDir, httpClient: notReadyClient);
    final notReadyManifest = VoicePackManifest(
      version: 'rc2-blocked',
      vocabSize: Rc2VoiceContract.vocabSize,
      encodingMode: Rc2VoiceContract.encodingMode,
      addBlank: false,
      sampleRate: Rc2VoiceContract.sampleRate,
      inference: const InferenceDefaults(),
      readyForDownload: false,
      variants: <VoiceVariant>[
        VoiceVariant(
          id: 'mixed_int8',
          filename: 'tupi_rc2_mixed_int8.onnx',
          downloadUrl: 'https://cdn.example.invalid/tupi_rc2_mixed_int8.onnx',
          sha256: 'a' * 64,
          sizeBytes: 100,
          isDefault: true,
          readyForDownload: true,
        ),
      ],
    );
    final blockedStatus = await mgrNotReady.downloadAndVerify(notReadyManifest);
    expect(blockedStatus.state, VoicePackState.error);
    expect(httpCalled, isFalse);
    mgrNotReady.dispose();

    // Stream sends 64 bytes when variant.sizeBytes == 32 -> abort, delete .part, error.
    var overflowCancelled = false;
    final overflowClient = MockClient.streaming((req, body) async {
      final stream = Stream<List<int>>.fromIterable(<List<int>>[
        Uint8List(20),
        Uint8List(44),
      ]).doOnCancel(() => overflowCancelled = true);
      return http.StreamedResponse(stream, 200, contentLength: 64);
    });
    final mgrOverflow = VoicePackManager(baseDir: tempDir, httpClient: overflowClient);
    final overflowManifest = VoicePackManifest(
      version: 'rc2-overflow',
      vocabSize: Rc2VoiceContract.vocabSize,
      encodingMode: Rc2VoiceContract.encodingMode,
      addBlank: false,
      sampleRate: Rc2VoiceContract.sampleRate,
      inference: const InferenceDefaults(),
      readyForDownload: true,
      variants: <VoiceVariant>[
        VoiceVariant(
          id: 'mixed_int8',
          filename: 'tupi_rc2_mixed_int8.onnx',
          downloadUrl: 'https://cdn.example.invalid/tupi_rc2_mixed_int8.onnx',
          sha256: 'a' * 64,
          sizeBytes: 32,
          isDefault: true,
          readyForDownload: true,
        ),
      ],
    );
    final overflowStatus = await mgrOverflow.downloadAndVerify(overflowManifest);
    expect(overflowStatus.state, VoicePackState.error);
    expect(overflowCancelled, isTrue);
    final partFile = File(
      '${tempDir.path}${Platform.pathSeparator}voice_packs${Platform.pathSeparator}rc2-overflow${Platform.pathSeparator}mixed_int8${Platform.pathSeparator}tupi_rc2_mixed_int8.onnx.part',
    );
    expect(partFile.existsSync(), isFalse);
    mgrOverflow.dispose();
  });
}

extension _DoOnCancelExt<T> on Stream<T> {
  Stream<T> doOnCancel(void Function() onCancel) {
    late StreamSubscription<T> sub;
    final controller = StreamController<T>();
    controller.onListen = () {
      sub = listen(
        controller.add,
        onError: controller.addError,
        onDone: controller.close,
      );
    };
    controller.onCancel = () async {
      onCancel();
      await sub.cancel();
    };
    return controller.stream;
  }
}
