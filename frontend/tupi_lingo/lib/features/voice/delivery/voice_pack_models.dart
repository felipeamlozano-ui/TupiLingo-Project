// Modelos e validação de contrato do voice pack RC2.

/// Constantes canônicas do contrato RC2 compartilhadas com backend e proto.
abstract final class VoicePackContract {
  static const int vocabSize = 37;
  static const String encodingMode = 'bos_eos_nopad';
  static const bool addBlank = false;
  static const int sampleRate = 22050;
  static const double defaultNoiseScale = 0.45;
  static const double defaultLengthScale = 1.0;
  static const double defaultSlowLengthScale = 1.25;
  static const double defaultNoiseW = 0.6;
  static const double floatTolerance = 1e-6;
  static const List<String> scalesOrder = <String>[
    'noise_scale',
    'length_scale',
    'noise_w',
  ];
  static const Set<String> allowedGateStatuses = <String>{
    'PASS',
    'FAIL',
    'PENDING',
  };
}

enum VoicePackState {
  notInstalled,
  downloading,
  verifying,
  ready,
  corrupted,
  error,
}

class VoicePackStatus {
  const VoicePackStatus({
    required this.state,
    this.progress = 0.0,
    this.version,
    this.variant,
    this.modelPath,
    this.sha256,
    this.errorMessage,
  });

  const VoicePackStatus.notInstalled({
    this.version,
    this.variant,
    this.errorMessage,
  })  : state = VoicePackState.notInstalled,
        progress = 0.0,
        modelPath = null,
        sha256 = null;

  final VoicePackState state;
  final double progress;
  final String? version;
  final VoiceVariant? variant;
  final String? modelPath;
  final String? sha256;
  final String? errorMessage;

  bool get isReady =>
      state == VoicePackState.ready &&
      modelPath != null &&
      modelPath!.isNotEmpty;

  VoicePackStatus copyWith({
    VoicePackState? state,
    double? progress,
    String? version,
    VoiceVariant? variant,
    String? modelPath,
    String? sha256,
    String? errorMessage,
    bool clearError = false,
    bool clearModel = false,
  }) {
    return VoicePackStatus(
      state: state ?? this.state,
      progress: progress ?? this.progress,
      version: version ?? this.version,
      variant: variant ?? this.variant,
      modelPath: clearModel ? null : (modelPath ?? this.modelPath),
      sha256: clearModel ? null : (sha256 ?? this.sha256),
      errorMessage: clearError ? null : (errorMessage ?? this.errorMessage),
    );
  }
}

class InferenceDefaults {
  const InferenceDefaults({
    this.noiseScale = VoicePackContract.defaultNoiseScale,
    this.lengthScale = VoicePackContract.defaultLengthScale,
    this.slowLengthScale = VoicePackContract.defaultSlowLengthScale,
    this.noiseW = VoicePackContract.defaultNoiseW,
    this.scalesOrder = VoicePackContract.scalesOrder,
  });

  factory InferenceDefaults.fromJson(Map<String, dynamic> json) {
    final rawOrder = json['scales_order'];
    final order = rawOrder is List
        ? rawOrder.map((e) => e.toString()).toList(growable: false)
        : const <String>[];

    return InferenceDefaults(
      noiseScale: _readDouble(json['noise_scale'], 'inference.noise_scale'),
      lengthScale: _readDouble(json['length_scale'], 'inference.length_scale'),
      slowLengthScale: _readDouble(
        json['slow_length_scale'],
        'inference.slow_length_scale',
      ),
      noiseW: _readDouble(json['noise_w'], 'inference.noise_w'),
      scalesOrder: order,
    );
  }

  final double noiseScale;
  final double lengthScale;
  final double slowLengthScale;
  final double noiseW;
  final List<String> scalesOrder;

  void validateContract() {
    if (scalesOrder.length != VoicePackContract.scalesOrder.length) {
      throw FormatException(
        'scales_order inválido: esperado ${VoicePackContract.scalesOrder}, '
        'recebido $scalesOrder.',
      );
    }
    for (var i = 0; i < VoicePackContract.scalesOrder.length; i++) {
      if (scalesOrder[i] != VoicePackContract.scalesOrder[i]) {
        throw FormatException(
          'scales_order inválido: esperado ${VoicePackContract.scalesOrder}, '
          'recebido $scalesOrder.',
        );
      }
    }
    _assertDefaultClose(
      noiseScale,
      VoicePackContract.defaultNoiseScale,
      'noise_scale',
    );
    _assertDefaultClose(
      lengthScale,
      VoicePackContract.defaultLengthScale,
      'length_scale',
    );
    _assertDefaultClose(
      slowLengthScale,
      VoicePackContract.defaultSlowLengthScale,
      'slow_length_scale',
    );
    _assertDefaultClose(
      noiseW,
      VoicePackContract.defaultNoiseW,
      'noise_w',
    );
  }

  static void _assertDefaultClose(
    double actual,
    double expected,
    String fieldName,
  ) {
    if (!actual.isFinite ||
        (actual - expected).abs() > VoicePackContract.floatTolerance) {
      throw FormatException(
        '$fieldName incompatível: esperado $expected, recebido $actual.',
      );
    }
  }

  Map<String, dynamic> toJson() => <String, dynamic>{
        'noise_scale': noiseScale,
        'length_scale': lengthScale,
        'slow_length_scale': slowLengthScale,
        'noise_w': noiseW,
        'scales_order': scalesOrder,
      };
}

/// Variante de modelo RC2.
///
/// Contrato 5b: [filename], [sha256] (hex lowercase 64) e [sizeBytes] referem-se
/// SEMPRE ao arquivo `.onnx` real. Metadados do bundle `.zip` ficam nos campos
/// opcionais `bundle_*`.
class VoiceVariant {
  const VoiceVariant({
    required this.id,
    required this.filename,
    required this.downloadUrl,
    required this.sha256,
    required this.sizeBytes,
    this.isDefault = false,
    this.readyForDownload = true,
    this.bundleFilename,
    this.bundleSha256,
    this.bundleSizeBytes,
    this.bundleUrl,
    this.gateStatus,
    this.sfmVsFp32Ratio,
    this.gatePassed,
    this.metrics,
  });

  factory VoiceVariant.fromJson(Map<String, dynamic> json) {
    if (json.containsKey('url')) {
      throw const FormatException(
        'variant não deve conter campo duplicado "url"; use "download_url".',
      );
    }
    final id = json['id'];
    final filename = json['filename'];
    if (id is! String || id.isEmpty) {
      throw const FormatException('variant.id deve ser uma string não vazia.');
    }
    if (filename is! String || filename.isEmpty) {
      throw const FormatException(
        'variant.filename deve ser uma string não vazia.',
      );
    }

    final rawSize = json['size_bytes'] ?? 0;
    if (rawSize is! num || rawSize < 0) {
      throw FormatException('variant.size_bytes inválido: $rawSize.');
    }

    final rawBundleSize = json['bundle_size_bytes'];
    if (rawBundleSize != null && (rawBundleSize is! num || rawBundleSize < 0)) {
      throw FormatException(
        'variant.bundle_size_bytes inválido: $rawBundleSize.',
      );
    }

    final rawGateStatus = json['gate_status'];
    String? gateStatus;
    if (rawGateStatus != null) {
      gateStatus = rawGateStatus.toString();
      if (!VoicePackContract.allowedGateStatuses.contains(gateStatus)) {
        throw FormatException('variant.gate_status inválido: $gateStatus.');
      }
    }

    final rawSfmRatio = json['sfm_vs_fp32_ratio'];
    double? sfmRatio;
    if (rawSfmRatio != null) {
      sfmRatio = _readDouble(rawSfmRatio, 'variant.sfm_vs_fp32_ratio');
      if (sfmRatio < 0) {
        throw FormatException(
          'variant.sfm_vs_fp32_ratio deve ser >= 0: $sfmRatio.',
        );
      }
    }

    final rawMetrics = json['metrics'];
    Map<String, dynamic>? metrics;
    if (rawMetrics != null) {
      if (rawMetrics is! Map<String, dynamic>) {
        throw const FormatException(
          'variant.metrics deve ser um objeto JSON.',
        );
      }
      metrics = Map<String, dynamic>.unmodifiable(rawMetrics);
    }

    final sha256 = (json['sha256'] ?? '').toString().trim().toLowerCase();
    final rawBundleSha = json['bundle_sha256'];
    final bundleSha256 = rawBundleSha?.toString().trim().toLowerCase();
    final rawBundleFilename = json['bundle_filename'];
    final bundleFilename = rawBundleFilename?.toString();
    final rawBundleUrl = json['bundle_url'];
    final bundleUrl = rawBundleUrl?.toString().trim();

    final downloadUrl = (json['download_url'] ?? '').toString().trim();
    if (downloadUrl.isNotEmpty) {
      final parsedUri = Uri.tryParse(downloadUrl);
      final targetPath = (parsedUri?.path ?? downloadUrl).toLowerCase();
      if (!targetPath.endsWith('.onnx')) {
        throw FormatException(
          'variant.download_url deve apontar para arquivo ".onnx" direto: $downloadUrl.',
        );
      }
    }

    return VoiceVariant(
      id: id,
      filename: filename,
      downloadUrl: downloadUrl,
      sha256: sha256,
      sizeBytes: rawSize.toInt(),
      isDefault: json['is_default'] == true,
      readyForDownload: json['ready_for_download'] is bool
          ? json['ready_for_download'] as bool
          : (downloadUrl.isNotEmpty && sha256.isNotEmpty),
      bundleFilename:
          (bundleFilename != null && bundleFilename.isNotEmpty)
              ? bundleFilename
              : null,
      bundleSha256:
          (bundleSha256 != null && bundleSha256.isNotEmpty) ? bundleSha256 : null,
      bundleSizeBytes: rawBundleSize?.toInt(),
      bundleUrl:
          (bundleUrl != null && bundleUrl.isNotEmpty) ? bundleUrl : null,
      gateStatus: gateStatus,
      sfmVsFp32Ratio: sfmRatio,
      gatePassed: json['gate_passed'] is bool ? json['gate_passed'] as bool : null,
      metrics: metrics,
    );
  }

  final String id;
  final String filename;
  final String downloadUrl;
  final String sha256;
  final int sizeBytes;
  final bool isDefault;
  final bool readyForDownload;
  final String? bundleFilename;
  final String? bundleSha256;
  final int? bundleSizeBytes;
  final String? bundleUrl;
  final String? gateStatus;
  final double? sfmVsFp32Ratio;
  final bool? gatePassed;
  final Map<String, dynamic>? metrics;

  Map<String, dynamic> toJson() => <String, dynamic>{
        'id': id,
        'filename': filename,
        'download_url': downloadUrl,
        'sha256': sha256,
        'size_bytes': sizeBytes,
        'is_default': isDefault,
        'ready_for_download': readyForDownload,
        if (bundleFilename != null) 'bundle_filename': bundleFilename,
        if (bundleSha256 != null) 'bundle_sha256': bundleSha256,
        if (bundleSizeBytes != null) 'bundle_size_bytes': bundleSizeBytes,
        if (bundleUrl != null) 'bundle_url': bundleUrl,
        if (gateStatus != null) 'gate_status': gateStatus,
        if (sfmVsFp32Ratio != null) 'sfm_vs_fp32_ratio': sfmVsFp32Ratio,
        if (gatePassed != null) 'gate_passed': gatePassed,
        if (metrics != null) 'metrics': metrics,
      };
}

class VoicePackManifest {
  const VoicePackManifest({
    required this.version,
    required this.vocabSize,
    required this.encodingMode,
    required this.addBlank,
    required this.sampleRate,
    required this.inference,
    required this.variants,
    this.status = 'ready',
    this.readyForDownload = true,
  });

  factory VoicePackManifest.fromJson(Map<String, dynamic> json) {
    final version = json['version'];
    if (version is! String || version.isEmpty) {
      throw const FormatException('manifest.version deve ser string não vazia.');
    }

    final vocabSize = json['vocab_size'];
    if (vocabSize is! int) {
      throw FormatException('manifest.vocab_size inválido: $vocabSize.');
    }

    final encodingMode = json['encoding_mode'];
    if (encodingMode is! String) {
      throw FormatException(
        'manifest.encoding_mode inválido: $encodingMode.',
      );
    }

    final addBlank = json['add_blank'];
    if (addBlank is! bool) {
      throw FormatException('manifest.add_blank inválido: $addBlank.');
    }

    final sampleRate = json['sample_rate'];
    if (sampleRate is! int) {
      throw FormatException('manifest.sample_rate inválido: $sampleRate.');
    }

    final rawInference = json['inference'];
    if (rawInference is! Map<String, dynamic>) {
      throw const FormatException('manifest.inference deve ser um objeto JSON.');
    }

    final rawVariants = json['variants'];
    final variants = <VoiceVariant>[];
    if (rawVariants is List) {
      for (final entry in rawVariants) {
        if (entry is Map<String, dynamic>) {
          variants.add(VoiceVariant.fromJson(entry));
        } else {
          throw const FormatException(
            'Cada item de manifest.variants deve ser um objeto JSON.',
          );
        }
      }
    }

    return VoicePackManifest(
      version: version,
      status: (json['status'] ?? 'ready').toString(),
      readyForDownload: json['ready_for_download'] is bool
          ? json['ready_for_download'] as bool
          : variants.any((v) => v.readyForDownload),
      vocabSize: vocabSize,
      encodingMode: encodingMode,
      addBlank: addBlank,
      sampleRate: sampleRate,
      inference: InferenceDefaults.fromJson(rawInference),
      variants: List<VoiceVariant>.unmodifiable(variants),
    );
  }

  final String version;
  final String status;
  final bool readyForDownload;
  final int vocabSize;
  final String encodingMode;
  final bool addBlank;
  final int sampleRate;
  final InferenceDefaults inference;
  final List<VoiceVariant> variants;

  /// Valida rigorosamente o contrato RC2 antes de aceitar download ou uso local.
  void validateContract() {
    if (version.trim().isEmpty) {
      throw const FormatException('manifest.version não pode ser vazio.');
    }
    if (vocabSize != VoicePackContract.vocabSize) {
      throw FormatException(
        'vocab_size incompatível: esperado ${VoicePackContract.vocabSize}, '
        'recebido $vocabSize.',
      );
    }
    if (encodingMode != VoicePackContract.encodingMode) {
      throw FormatException(
        'encoding_mode incompatível: esperado ${VoicePackContract.encodingMode}, '
        'recebido $encodingMode.',
      );
    }
    if (addBlank != VoicePackContract.addBlank) {
      throw FormatException(
        'add_blank incompatível: esperado ${VoicePackContract.addBlank}, '
        'recebido $addBlank.',
      );
    }
    if (sampleRate != VoicePackContract.sampleRate) {
      throw FormatException(
        'sample_rate incompatível: esperado ${VoicePackContract.sampleRate}, '
        'recebido $sampleRate.',
      );
    }
    inference.validateContract();
  }

  /// Seleciona uma variante (`mixed_int8` por padrão, `fp16` opcional).
  VoiceVariant? selectVariant({String? preferredId}) {
    if (variants.isEmpty) {
      return null;
    }
    if (preferredId != null && preferredId.isNotEmpty) {
      for (final variant in variants) {
        if (variant.id == preferredId) {
          return variant;
        }
      }
      return null;
    }
    for (final variant in variants) {
      if (variant.id == 'mixed_int8') {
        return variant;
      }
    }
    for (final variant in variants) {
      if (variant.isDefault) {
        return variant;
      }
    }
    for (final variant in variants) {
      if (variant.id == 'fp16') {
        return variant;
      }
    }
    return variants.first;
  }

  Map<String, dynamic> toJson() => <String, dynamic>{
        'version': version,
        'status': status,
        'ready_for_download': readyForDownload,
        'vocab_size': vocabSize,
        'encoding_mode': encodingMode,
        'add_blank': addBlank,
        'sample_rate': sampleRate,
        'inference': inference.toJson(),
        'variants': variants.map((v) => v.toJson()).toList(growable: false),
      };
}

double _readDouble(dynamic value, String fieldName) {
  if (value is num && value.toDouble().isFinite) {
    return value.toDouble();
  }
  throw FormatException('$fieldName deve ser um número finito: $value.');
}
