import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:math' as math;
import 'dart:typed_data';

import 'package:crypto/crypto.dart';

import '../domain/tts_contract.dart';
import 'voice_pack_manager.dart';

class _CacheEntry {
  _CacheEntry({
    required this.modelVersion,
    required this.sizeBytes,
    required this.lastUsedMicros,
  });

  factory _CacheEntry.fromJson(Map<String, dynamic> json) {
    return _CacheEntry(
      modelVersion: (json['modelVersion'] ?? '').toString(),
      sizeBytes: (json['sizeBytes'] as num?)?.toInt() ?? 0,
      lastUsedMicros: (json['lastUsedMicros'] as num?)?.toInt() ?? 0,
    );
  }

  String modelVersion;
  int sizeBytes;
  int lastUsedMicros;

  Map<String, dynamic> toJson() => <String, dynamic>{
        'modelVersion': modelVersion,
        'sizeBytes': sizeBytes,
        'lastUsedMicros': lastUsedMicros,
      };
}

/// Cache LRU em disco para WAVs sintetizados pelo modelo neural RC2.
///
/// Todas as operações de índice/disco são serializadas por mutex assíncrono
/// para evitar corridas entre `speak()`, `prefetchNext()` e invalidação.
class SynthesizedAudioCache {
  SynthesizedAudioCache({
    required this.baseDir,
    this.maxBytes = defaultMaxBytes,
  }) {
    if (maxBytes < 0) {
      throw ArgumentError.value(maxBytes, 'maxBytes', 'Deve ser >= 0.');
    }
  }

  static const int defaultMaxBytes = 50 * 1024 * 1024;
  static const String _cacheDirName = 'audio_cache';
  static const String _indexFileName = 'index.json';
  static final RegExp _multiSpaceRe = RegExp(r'\s+');

  final Directory baseDir;
  final int maxBytes;

  final Map<String, _CacheEntry> _entries = <String, _CacheEntry>{};
  int _currentSizeBytes = 0;
  int _lastTick = 0;
  Future<void>? _initFuture;
  Future<void> _opChain = Future<void>.value();

  int get currentSizeBytes => _currentSizeBytes;

  Directory get _cacheDir =>
      Directory('${baseDir.absolute.path}${Platform.pathSeparator}$_cacheDirName');

  File get _indexFile =>
      File('${_cacheDir.path}${Platform.pathSeparator}$_indexFileName');

  /// Normaliza texto Tupi: trim, lowercase e colapso de espaços.
  static String normalizeText(String text) {
    return text.trim().toLowerCase().replaceAll(_multiSpaceRe, ' ');
  }

  /// Gera chave determinística SHA-256 de `<normText>|<modelVersion>|<speed.id>`.
  static String buildCacheKey(
    String normText,
    String modelVersion,
    SpeechSpeed speed,
  ) {
    final normalized = normalizeText(normText);
    final version = modelVersion.trim();
    final payload = '$normalized|$version|${speed.id}';
    return sha256.convert(utf8.encode(payload)).toString();
  }

  File _resolveAudioFile(String cacheKey) {
    final safeKey = VoicePackManager.validateSafeSegment(cacheKey, 'cacheKey');
    final file = File(
      '${_cacheDir.path}${Platform.pathSeparator}$safeKey.wav',
    );
    final expectedParent = _cacheDir.absolute.path.toLowerCase();
    final actualParent = file.parent.absolute.path.toLowerCase();
    if (actualParent != expectedParent) {
      throw ArgumentError('Chave de cache fora do diretório permitido.');
    }
    return file;
  }

  int _nextTick() {
    final now = DateTime.now().microsecondsSinceEpoch;
    _lastTick = math.max(now, _lastTick + 1);
    return _lastTick;
  }

  Future<T> _synchronized<T>(Future<T> Function() action) {
    final completer = Completer<T>();
    _opChain = _opChain.then((_) async {
      try {
        completer.complete(await action());
      } on Object catch (error, stackTrace) {
        completer.completeError(error, stackTrace);
      }
    });
    return completer.future;
  }

  Future<void> _ensureInitializedLocked() {
    final existing = _initFuture;
    if (existing != null) {
      return existing;
    }
    late final Future<void> created;
    created = _doInitialize().catchError((Object error, StackTrace stackTrace) {
      // Permite retry automático na próxima chamada após falha transitória de I/O.
      if (identical(_initFuture, created)) {
        _initFuture = null;
      }
      Error.throwWithStackTrace(error, stackTrace);
    });
    _initFuture = created;
    return created;
  }

  Future<void> ensureInitialized() {
    return _synchronized(_ensureInitializedLocked);
  }

  Future<void> _doInitialize() async {
    await _cacheDir.create(recursive: true);
    _entries.clear();
    _currentSizeBytes = 0;

    if (await _indexFile.exists()) {
      try {
        final raw = await _indexFile.readAsString();
        final decoded = jsonDecode(raw);
        if (decoded is Map<String, dynamic>) {
          for (final entry in decoded.entries) {
            final value = entry.value;
            if (value is! Map<String, dynamic>) {
              continue;
            }
            File file;
            try {
              file = _resolveAudioFile(entry.key);
            } on ArgumentError {
              continue;
            }
            if (!await file.exists()) {
              continue;
            }
            final parsed = _CacheEntry.fromJson(value);
            final diskSize = await file.length();
            parsed.sizeBytes = diskSize;
            _entries[entry.key] = parsed;
            _currentSizeBytes += diskSize;
            if (parsed.lastUsedMicros > _lastTick) {
              _lastTick = parsed.lastUsedMicros;
            }
          }
        }
      } on FormatException {
        _entries.clear();
        _currentSizeBytes = 0;
      }
    }

    await _sweepOrphansAndTempsLocked();
    await _evictIfNeededLocked();
    await _persistIndexLocked();
  }

  /// Remove arquivos `*.tmp` remanescentes e `.wav` órfãos fora de `index.json`.
  Future<void> _sweepOrphansAndTempsLocked() async {
    if (!await _cacheDir.exists()) {
      return;
    }
    final knownFilenames = _entries.keys.map((k) => '$k.wav').toSet();
    await for (final entity in _cacheDir.list(followLinks: false)) {
      if (entity is! File) {
        continue;
      }
      final name = entity.uri.pathSegments.last;
      if (name == _indexFileName) {
        continue;
      }
      if (name.endsWith('.tmp') ||
          (name.endsWith('.wav') && !knownFilenames.contains(name))) {
        await entity.delete();
      }
    }
  }

  Future<void> _persistIndexLocked() async {
    await _cacheDir.create(recursive: true);
    final payload = <String, dynamic>{
      for (final entry in _entries.entries) entry.key: entry.value.toJson(),
    };
    final tmpFile = File('${_indexFile.path}.tmp');
    await tmpFile.writeAsString(jsonEncode(payload), flush: true);
    if (await _indexFile.exists()) {
      await _indexFile.delete();
    }
    await tmpFile.rename(_indexFile.path);
  }

  Future<File?> _getFileLocked(String cacheKey) async {
    await _ensureInitializedLocked();
    final safeKey = VoicePackManager.validateSafeSegment(cacheKey, 'cacheKey');
    final entry = _entries[safeKey];
    if (entry == null) {
      return null;
    }
    final file = _resolveAudioFile(safeKey);
    if (!await file.exists()) {
      _entries.remove(safeKey);
      _currentSizeBytes = math.max(0, _currentSizeBytes - entry.sizeBytes);
      await _persistIndexLocked();
      return null;
    }
    entry.lastUsedMicros = _nextTick();
    await _persistIndexLocked();
    return file;
  }

  Future<File?> getFile(String cacheKey) {
    return _synchronized(() => _getFileLocked(cacheKey));
  }

  Future<Uint8List?> get(String cacheKey) {
    return _synchronized(() async {
      final file = await _getFileLocked(cacheKey);
      if (file == null) {
        return null;
      }
      return file.readAsBytes();
    });
  }

  Future<File> put(
    String cacheKey,
    Uint8List wavBytes, {
    required String modelVersion,
  }) {
    return _synchronized(() async {
      await _ensureInitializedLocked();
      final safeKey = VoicePackManager.validateSafeSegment(cacheKey, 'cacheKey');
      final targetFile = _resolveAudioFile(safeKey);
      final tmpFile = File('${targetFile.path}.tmp');

      await tmpFile.writeAsBytes(wavBytes, flush: true);
      if (await targetFile.exists()) {
        await targetFile.delete();
      }
      await tmpFile.rename(targetFile.path);

      final previous = _entries.remove(safeKey);
      if (previous != null) {
        _currentSizeBytes = math.max(0, _currentSizeBytes - previous.sizeBytes);
      }

      _entries[safeKey] = _CacheEntry(
        modelVersion: modelVersion.trim(),
        sizeBytes: wavBytes.length,
        lastUsedMicros: _nextTick(),
      );
      _currentSizeBytes += wavBytes.length;

      await _evictIfNeededLocked(protectKey: safeKey);
      await _persistIndexLocked();
      return targetFile;
    });
  }

  Future<void> _evictIfNeededLocked({String? protectKey}) async {
    if (_currentSizeBytes <= maxBytes) {
      return;
    }
    final sortedKeys = _entries.keys.toList(growable: false)
      ..sort(
        (a, b) =>
            _entries[a]!.lastUsedMicros.compareTo(_entries[b]!.lastUsedMicros),
      );

    for (final key in sortedKeys) {
      if (_currentSizeBytes <= maxBytes) {
        break;
      }
      if (key == protectKey && _entries.length > 1) {
        continue;
      }
      final removed = _entries.remove(key);
      if (removed == null) {
        continue;
      }
      _currentSizeBytes = math.max(0, _currentSizeBytes - removed.sizeBytes);
      final file = _resolveAudioFile(key);
      if (await file.exists()) {
        await file.delete();
      }
    }
  }

  Future<int> invalidateOtherVersions(String activeModelVersion) {
    return _synchronized(() async {
      await _ensureInitializedLocked();
      final keep = activeModelVersion.trim();
      final toRemove = _entries.entries
          .where((e) => e.value.modelVersion != keep)
          .map((e) => e.key)
          .toList(growable: false);

      for (final key in toRemove) {
        final removed = _entries.remove(key);
        if (removed != null) {
          _currentSizeBytes = math.max(0, _currentSizeBytes - removed.sizeBytes);
        }
        final file = _resolveAudioFile(key);
        if (await file.exists()) {
          await file.delete();
        }
      }
      if (toRemove.isNotEmpty) {
        await _persistIndexLocked();
      }
      return toRemove.length;
    });
  }

  Future<void> clear() {
    return _synchronized(() async {
      await _ensureInitializedLocked();
      _entries.clear();
      _currentSizeBytes = 0;
      if (await _cacheDir.exists()) {
        await for (final entity in _cacheDir.list(followLinks: false)) {
          if (entity is File) {
            await entity.delete();
          }
        }
      }
      await _persistIndexLocked();
    });
  }
}
