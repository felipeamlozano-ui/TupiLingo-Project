import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:isolate';

import 'package:crypto/crypto.dart';
import 'package:http/http.dart' as http;

import 'voice_pack_models.dart';

/// Calcula SHA-256 em isolate separado para evitar CPU jank na UI thread.
Future<String> _computeFileSha256HexInIsolate(String filePath) {
  return Isolate.run<String>(() async {
    final file = File(filePath);
    final digest = await sha256.bind(file.openRead()).first;
    return digest.toString().toLowerCase();
  });
}

/// Gerenciador de entrega de voice packs RC2 com download resumível,
/// gravação atômica (.part -> SHA-256 em isolate -> .onnx), dedup por variante
/// e proteção contra path traversal.
class VoicePackManager {
  VoicePackManager({
    required this.baseDir,
    http.Client? httpClient,
    bool ownsHttpClient = false,
    this.allowInsecureHttpForTesting = false,
  })  : _httpClient = httpClient ?? http.Client(),
        _ownsHttpClient = httpClient == null || ownsHttpClient;

  static const String _packsDirName = 'voice_packs';
  static const int _hardMaxDownloadBytes = 256 * 1024 * 1024;
  static final RegExp _safeSegmentRe = RegExp(r'^[A-Za-z0-9._-]+$');
  static final RegExp _sha256LowerRe = RegExp(r'^[0-9a-f]{64}$');

  final Directory baseDir;
  final http.Client _httpClient;
  final bool _ownsHttpClient;

  /// Permite `http://` apenas em testes locais; em produção exige `https://`.
  final bool allowInsecureHttpForTesting;

  final StreamController<VoicePackStatus> _statusController =
      StreamController<VoicePackStatus>.broadcast();
  final Map<String, Future<VoicePackStatus>> _inFlightDownloads =
      <String, Future<VoicePackStatus>>{};

  VoicePackStatus _currentStatus = const VoicePackStatus.notInstalled();
  bool _disposed = false;

  Stream<VoicePackStatus> get statusStream => _statusController.stream;
  VoicePackStatus get currentStatus => _currentStatus;

  void _emit(VoicePackStatus next) {
    _currentStatus = next;
    if (!_disposed && !_statusController.isClosed) {
      _statusController.add(next);
    }
  }

  /// Valida um único segmento de caminho contra traversal e caracteres inseguros.
  static String validateSafeSegment(String value, String fieldName) {
    if (value.isEmpty) {
      throw ArgumentError('$fieldName não pode ser vazio.');
    }
    if (value == '.' ||
        value == '..' ||
        value.contains('..') ||
        value.contains('/') ||
        value.contains(r'\') ||
        value.contains(':') ||
        value.contains('\u0000')) {
      throw ArgumentError('$fieldName contém sequência de caminho inválida.');
    }
    if (!_safeSegmentRe.hasMatch(value)) {
      throw ArgumentError('$fieldName contém caracteres não permitidos.');
    }
    return value;
  }

  static String _canonicalizePath(String rawPath) {
    final normalized = rawPath.replaceAll(r'\', '/');
    final isWindowsDrive = RegExp(r'^[A-Za-z]:/').hasMatch(normalized);
    final hasLeadingSlash = normalized.startsWith('/');
    final prefix = isWindowsDrive
        ? '${normalized.substring(0, 2).toLowerCase()}/'
        : (hasLeadingSlash ? '/' : '');
    final body = isWindowsDrive
        ? normalized.substring(3)
        : (hasLeadingSlash ? normalized.substring(1) : normalized);

    final parts = <String>[];
    for (final part in body.split('/')) {
      if (part.isEmpty || part == '.') {
        continue;
      }
      if (part == '..') {
        if (parts.isNotEmpty) {
          parts.removeLast();
        }
        continue;
      }
      parts.add(Platform.isWindows ? part.toLowerCase() : part);
    }
    return '$prefix${parts.join('/')}';
  }

  static String _resolveTargetPath(Directory root, List<String> segments) {
    final rootCanonical = _canonicalizePath(root.absolute.path);
    final buffer = StringBuffer(root.absolute.path);
    for (final segment in segments) {
      if (!buffer.toString().endsWith(Platform.pathSeparator)) {
        buffer.write(Platform.pathSeparator);
      }
      buffer.write(segment);
    }
    final candidatePath = buffer.toString();
    final candidateCanonical = _canonicalizePath(candidatePath);
    final expectedPrefix =
        rootCanonical.endsWith('/') ? rootCanonical : '$rootCanonical/';
    if (!candidateCanonical.startsWith(expectedPrefix)) {
      throw ArgumentError('Caminho fora do diretório base permitido.');
    }
    return candidatePath;
  }

  File _resolveVariantFile(
    String version,
    String variantId,
    String filename,
  ) {
    final safeVersion = validateSafeSegment(version, 'version');
    final safeVariantId = validateSafeSegment(variantId, 'variant.id');
    final safeFilename = validateSafeSegment(filename, 'variant.filename');
    final resolved = _resolveTargetPath(
      baseDir,
      <String>[_packsDirName, safeVersion, safeVariantId, safeFilename],
    );
    return File(resolved);
  }

  Directory _resolveVersionDir(String version) {
    final safeVersion = validateSafeSegment(version, 'version');
    final resolved = _resolveTargetPath(
      baseDir,
      <String>[_packsDirName, safeVersion],
    );
    return Directory(resolved);
  }

  Directory _packsRootDir() {
    final resolved = _resolveTargetPath(baseDir, const <String>[_packsDirName]);
    return Directory(resolved);
  }

  /// Calcula SHA-256 fora da UI thread e compara com o digest esperado.
  Future<bool> verifyFileSha256(File file, String expectedSha256) async {
    final normalizedExpected = expectedSha256.trim().toLowerCase();
    if (!_sha256LowerRe.hasMatch(normalizedExpected)) {
      return false;
    }
    if (!await file.exists()) {
      return false;
    }
    final actualHex = await _computeFileSha256HexInIsolate(file.path);
    return actualHex == normalizedExpected;
  }

  Future<VoicePackStatus> loadManifestAndCheckLocal(
    VoicePackManifest manifest, {
    String? preferredVariantId,
  }) async {
    VoiceVariant? variant;
    try {
      manifest.validateContract();
      variant = manifest.selectVariant(preferredId: preferredVariantId);
      if (variant == null) {
        final next = VoicePackStatus(
          state: VoicePackState.error,
          version: manifest.version,
          errorMessage: 'Nenhuma variante compatível encontrada no manifesto.',
        );
        _emit(next);
        return next;
      }

      final modelFile = _resolveVariantFile(
        manifest.version,
        variant.id,
        variant.filename,
      );

      if (!await modelFile.exists()) {
        final next = VoicePackStatus.notInstalled(
          version: manifest.version,
          variant: variant,
        );
        _emit(next);
        return next;
      }

      final expectedSha = variant.sha256.trim().toLowerCase();
      if (!_sha256LowerRe.hasMatch(expectedSha)) {
        final next = VoicePackStatus(
          state: VoicePackState.error,
          version: manifest.version,
          variant: variant,
          errorMessage: 'Manifesto sem SHA-256 válido para verificação.',
        );
        _emit(next);
        return next;
      }

      _emit(
        VoicePackStatus(
          state: VoicePackState.verifying,
          progress: 1.0,
          version: manifest.version,
          variant: variant,
        ),
      );

      final isValid = await verifyFileSha256(modelFile, expectedSha);
      if (!isValid) {
        final next = VoicePackStatus(
          state: VoicePackState.corrupted,
          version: manifest.version,
          variant: variant,
          errorMessage: 'Divergência de SHA-256 no modelo local.',
        );
        _emit(next);
        return next;
      }

      final ready = VoicePackStatus(
        state: VoicePackState.ready,
        progress: 1.0,
        version: manifest.version,
        variant: variant,
        modelPath: modelFile.path,
        sha256: expectedSha,
      );
      _emit(ready);
      return ready;
    } on FormatException catch (exc) {
      final next = VoicePackStatus(
        state: VoicePackState.error,
        version: manifest.version,
        variant: variant,
        errorMessage: 'Contrato de manifesto inválido: ${exc.message}',
      );
      _emit(next);
      return next;
    } on ArgumentError catch (exc) {
      final next = VoicePackStatus(
        state: VoicePackState.error,
        version: manifest.version,
        variant: variant,
        errorMessage: 'Caminho de voice pack inválido: ${exc.message}',
      );
      _emit(next);
      return next;
    }
  }

  /// Faz download resumível e deduplicado por `(version, variant.id)`.
  Future<VoicePackStatus> downloadAndVerify(
    VoicePackManifest manifest, {
    String? preferredVariantId,
    bool overwriteExisting = false,
  }) {
    final selected = manifest.selectVariant(preferredId: preferredVariantId);
    final lockKey = selected == null
        ? '${manifest.version}::__none__'
        : '${manifest.version}::${selected.id}';
    final existing = _inFlightDownloads[lockKey];
    if (existing != null) {
      return existing;
    }

    final future = _downloadAndVerifyInternal(
      manifest,
      preferredVariantId: preferredVariantId,
      overwriteExisting: overwriteExisting,
    );
    _inFlightDownloads[lockKey] = future;
    future.whenComplete(() {
      if (identical(_inFlightDownloads[lockKey], future)) {
        _inFlightDownloads.remove(lockKey);
      }
    });
    return future;
  }

  Future<VoicePackStatus> _downloadAndVerifyInternal(
    VoicePackManifest manifest, {
    String? preferredVariantId,
    bool overwriteExisting = false,
  }) async {
    VoiceVariant? variant;
    File? partFile;
    try {
      manifest.validateContract();
      variant = manifest.selectVariant(preferredId: preferredVariantId);
      if (variant == null) {
        final next = VoicePackStatus(
          state: VoicePackState.error,
          version: manifest.version,
          errorMessage: 'Nenhuma variante compatível encontrada no manifesto.',
        );
        _emit(next);
        return next;
      }

      final modelFile = _resolveVariantFile(
        manifest.version,
        variant.id,
        variant.filename,
      );
      partFile = File('${modelFile.path}.part');

      if (!manifest.readyForDownload || !variant.readyForDownload) {
        await _deleteIfExists(partFile);
        final next = VoicePackStatus(
          state: VoicePackState.error,
          version: manifest.version,
          variant: variant,
          errorMessage: !manifest.readyForDownload
              ? 'Manifesto ainda não está pronto para download.'
              : 'Variante ainda não está disponível para download.',
        );
        _emit(next);
        return next;
      }

      final expectedSha = variant.sha256.trim().toLowerCase();
      if (!_sha256LowerRe.hasMatch(expectedSha)) {
        await _deleteIfExists(partFile);
        final next = VoicePackStatus(
          state: VoicePackState.error,
          version: manifest.version,
          variant: variant,
          errorMessage: 'SHA-256 ausente ou inválido no manifesto.',
        );
        _emit(next);
        return next;
      }

      if (variant.downloadUrl.isEmpty) {
        await _deleteIfExists(partFile);
        final next = VoicePackStatus(
          state: VoicePackState.error,
          version: manifest.version,
          variant: variant,
          errorMessage: 'URL de download ausente para a variante.',
        );
        _emit(next);
        return next;
      }

      final uri = Uri.tryParse(variant.downloadUrl);
      final allowedScheme = uri != null &&
          uri.hasScheme &&
          (uri.scheme == 'https' ||
              (allowInsecureHttpForTesting && uri.scheme == 'http'));
      if (!allowedScheme) {
        await _deleteIfExists(partFile);
        final next = VoicePackStatus(
          state: VoicePackState.error,
          version: manifest.version,
          variant: variant,
          errorMessage:
              'URL de download inválida: apenas HTTPS é permitido em produção.',
        );
        _emit(next);
        return next;
      }

      if (_disposed) {
        return _currentStatus;
      }

      await modelFile.parent.create(recursive: true);

      if (!overwriteExisting && await modelFile.exists()) {
        _emit(
          VoicePackStatus(
            state: VoicePackState.verifying,
            progress: 1.0,
            version: manifest.version,
            variant: variant,
          ),
        );
        if (await verifyFileSha256(modelFile, expectedSha)) {
          final ready = VoicePackStatus(
            state: VoicePackState.ready,
            progress: 1.0,
            version: manifest.version,
            variant: variant,
            modelPath: modelFile.path,
            sha256: expectedSha,
          );
          _emit(ready);
          return ready;
        }
        await _deleteIfExists(modelFile);
      }

      var existingBytes = 0;
      if (await partFile.exists()) {
        existingBytes = await partFile.length();
      }

      final request = http.Request('GET', uri);
      if (existingBytes > 0) {
        request.headers['Range'] = 'bytes=$existingBytes-';
      }

      _emit(
        VoicePackStatus(
          state: VoicePackState.downloading,
          progress: _computeProgress(existingBytes, variant.sizeBytes),
          version: manifest.version,
          variant: variant,
        ),
      );

      final response = await _httpClient.send(request);
      final statusCode = response.statusCode;

      if (_disposed) {
        await _cancelResponseStream(response.stream);
        return _currentStatus;
      }

      if (statusCode == 416 && existingBytes > 0) {
        await _cancelResponseStream(response.stream);
        // Arquivo .part já pode estar completo; segue para verificação SHA-256.
      } else if (statusCode == 206 || statusCode == 200) {
        final append = statusCode == 206 && existingBytes > 0;
        var received = append ? existingBytes : 0;
        final totalBytes = _resolveTotalBytes(
          response.contentLength,
          append ? existingBytes : 0,
          variant.sizeBytes,
        );

        final maxAllowedBytes =
            variant.sizeBytes > 0 ? variant.sizeBytes : _hardMaxDownloadBytes;
        if (received > maxAllowedBytes) {
          await _cancelResponseStream(response.stream);
          await _deleteIfExists(partFile);
          final next = VoicePackStatus(
            state: VoicePackState.error,
            version: manifest.version,
            variant: variant,
            errorMessage:
                'Download excedeu o tamanho máximo permitido ($maxAllowedBytes bytes).',
          );
          _emit(next);
          return next;
        }

        final sink = partFile.openWrite(
          mode: append ? FileMode.writeOnlyAppend : FileMode.write,
        );
        var abortedByDispose = false;
        var exceededByteCap = false;
        try {
          await for (final chunk in response.stream) {
            if (_disposed) {
              abortedByDispose = true;
              break;
            }
            if (received + chunk.length > maxAllowedBytes) {
              exceededByteCap = true;
              break;
            }
            sink.add(chunk);
            received += chunk.length;
            _emit(
              VoicePackStatus(
                state: VoicePackState.downloading,
                progress: _computeProgress(received, totalBytes),
                version: manifest.version,
                variant: variant,
              ),
            );
          }
          if (!exceededByteCap && !abortedByDispose) {
            await sink.flush();
          }
        } finally {
          await sink.close();
        }
        if (exceededByteCap) {
          await _cancelResponseStream(response.stream);
          await _deleteIfExists(partFile);
          final next = VoicePackStatus(
            state: VoicePackState.error,
            version: manifest.version,
            variant: variant,
            errorMessage:
                'Stream HTTP excedeu o limite permitido ($maxAllowedBytes bytes).',
          );
          _emit(next);
          return next;
        }
        if (abortedByDispose || _disposed) {
          return _currentStatus;
        }
      } else {
        await _cancelResponseStream(response.stream);
        final next = VoicePackStatus(
          state: VoicePackState.error,
          version: manifest.version,
          variant: variant,
          errorMessage: 'Falha HTTP ao baixar voice pack ($statusCode).',
        );
        _emit(next);
        return next;
      }

      _emit(
        VoicePackStatus(
          state: VoicePackState.verifying,
          progress: 1.0,
          version: manifest.version,
          variant: variant,
        ),
      );

      final valid = await verifyFileSha256(partFile, expectedSha);
      if (_disposed) {
        return _currentStatus;
      }
      if (!valid) {
        await _deleteIfExists(partFile);
        final corrupted = VoicePackStatus(
          state: VoicePackState.corrupted,
          version: manifest.version,
          variant: variant,
          errorMessage: 'Falha na verificação SHA-256; download descartado.',
        );
        _emit(corrupted);
        return corrupted;
      }

      // Rename atômico (no Windows, remove destino anterior se existir).
      if (await modelFile.exists()) {
        await modelFile.delete();
      }
      await partFile.rename(modelFile.path);

      final localManifestFile = File(
        '${modelFile.parent.path}${Platform.pathSeparator}manifest.json',
      );
      await localManifestFile.writeAsString(
        jsonEncode(manifest.toJson()),
        flush: true,
      );

      final ready = VoicePackStatus(
        state: VoicePackState.ready,
        progress: 1.0,
        version: manifest.version,
        variant: variant,
        modelPath: modelFile.path,
        sha256: expectedSha,
      );
      _emit(ready);
      return ready;
    } on FormatException catch (exc) {
      if (partFile != null) {
        await _deleteIfExists(partFile);
      }
      final next = VoicePackStatus(
        state: VoicePackState.error,
        version: manifest.version,
        variant: variant,
        errorMessage: 'Contrato de manifesto inválido: ${exc.message}',
      );
      _emit(next);
      return next;
    } on ArgumentError catch (exc) {
      if (partFile != null) {
        await _deleteIfExists(partFile);
      }
      final next = VoicePackStatus(
        state: VoicePackState.error,
        version: manifest.version,
        variant: variant,
        errorMessage: 'Caminho de voice pack inválido: ${exc.message}',
      );
      _emit(next);
      return next;
    } on Object catch (exc) {
      final next = VoicePackStatus(
        state: VoicePackState.error,
        version: manifest.version,
        variant: variant,
        errorMessage: 'Erro ao baixar voice pack: $exc',
      );
      _emit(next);
      return next;
    }
  }

  /// Remove arquivos `.part` órfãos dentro de `voice_packs/`.
  Future<int> cleanupOrphanPartFiles({Duration? olderThan}) async {
    final root = _packsRootDir();
    if (!await root.exists()) {
      return 0;
    }
    final cutoff =
        olderThan == null ? null : DateTime.now().subtract(olderThan);
    var removed = 0;
    await for (final entity in root.list(recursive: true, followLinks: false)) {
      if (entity is! File || !entity.path.endsWith('.part')) {
        continue;
      }
      if (_inFlightDownloads.isNotEmpty) {
        final isActive = _inFlightDownloads.keys.any((key) {
          final sep = key.indexOf('::');
          if (sep <= 0) {
            return false;
          }
          final version = key.substring(0, sep);
          final variantId = key.substring(sep + 2);
          final normalized = entity.path.replaceAll(r'\', '/');
          return normalized.contains('/$version/$variantId/');
        });
        if (isActive) {
          continue;
        }
      }
      if (cutoff != null) {
        final stat = await entity.stat();
        if (stat.modified.isAfter(cutoff)) {
          continue;
        }
      }
      await entity.delete();
      removed++;
    }
    return removed;
  }

  Future<void> deleteVersion(String version) async {
    final versionDir = _resolveVersionDir(version);
    if (await versionDir.exists()) {
      await versionDir.delete(recursive: true);
    }
    if (_currentStatus.version == version) {
      _emit(const VoicePackStatus.notInstalled());
    }
  }

  Future<int> cleanupOldVersions(String keepVersion) async {
    final safeKeep = validateSafeSegment(keepVersion, 'keepVersion');
    final root = _packsRootDir();
    if (!await root.exists()) {
      return 0;
    }

    var removed = 0;
    await for (final entity in root.list(followLinks: false)) {
      if (entity is! Directory) {
        continue;
      }
      final name = entity.uri.pathSegments
          .where((segment) => segment.isNotEmpty)
          .last;
      if (name != safeKeep) {
        await entity.delete(recursive: true);
        removed++;
      }
    }
    return removed;
  }

  Future<void> dispose() async {
    if (_disposed) {
      return;
    }
    _disposed = true;
    await _statusController.close();
    if (_ownsHttpClient) {
      _httpClient.close();
    }
  }

  static Future<void> _cancelResponseStream(http.ByteStream stream) async {
    try {
      await stream.listen((_) {}).cancel();
    } on Object {
      // Stream já encerrada/abortada pelo transporte.
    }
  }

  static double _computeProgress(int received, int total) {
    if (total <= 0) {
      return 0.0;
    }
    final ratio = received / total;
    if (ratio < 0.0) {
      return 0.0;
    }
    if (ratio > 1.0) {
      return 1.0;
    }
    return ratio;
  }

  static int _resolveTotalBytes(
    int? contentLength,
    int offset,
    int manifestSize,
  ) {
    if (contentLength != null && contentLength > 0) {
      return offset + contentLength;
    }
    return manifestSize;
  }

  static Future<void> _deleteIfExists(File file) async {
    if (await file.exists()) {
      await file.delete();
    }
  }
}
