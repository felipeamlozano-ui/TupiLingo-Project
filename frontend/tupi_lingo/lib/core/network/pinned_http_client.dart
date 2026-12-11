import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';
import 'package:crypto/crypto.dart';
import 'package:flutter/foundation.dart';
import 'package:http/http.dart' as http;
import 'package:http/io_client.dart';

/// Factory top-level para integração via import condicional com [ApiClient] fora do Web.
http.Client createPinnedHttpClient() => IOClient(PinnedHttpClient.getClient());

/// Cliente HTTP com Certificate Pinning (SPKI SHA-256) e imposição de TLS.
/// Protege a comunicação cliente-servidor contra interceptações Man-In-The-Middle (MITM),
/// mesmo se certificados raiz maliciosos forem instalados no dispositivo do usuário.
class PinnedHttpClient {
  static HttpClient? _clientInstance;

  /// Pins SPKI SHA-256 configurados via `--dart-define=PINNED_SPKI_SHA256=hash1,hash2`
  /// (aceita hexadecimal lowercase/uppercase ou base64).
  static const String _envPinnedSpki = String.fromEnvironment(
    'PINNED_SPKI_SHA256',
    defaultValue: '',
  );

  /// Pins adicionais definidos em runtime/configuração se necessário.
  static final Set<String> _pinnedSpkiHashes = _parsePins(_envPinnedSpki);

  /// Modo estrito de pinning (em desenvolvimento local, permite 127.0.0.1 / localhost / 10.0.2.2)
  static bool strictPinningEnabled = !kDebugMode;

  static Set<String> _parsePins(String raw) {
    if (raw.trim().isEmpty) return <String>{};
    return raw
        .split(',')
        .map((e) => e.trim())
        .where((e) => e.isNotEmpty)
        .toSet();
  }

  static bool _isLocalDevHost(String host) =>
      host == 'localhost' || host == '127.0.0.1' || host == '10.0.2.2';

  /// Extrai os bytes DER do SubjectPublicKeyInfo (SPKI) de um certificado X.509.
  static Uint8List? _extractSpkiDer(Uint8List certDer) {
    try {
      // Certificate ::= SEQUENCE { tbsCertificate, signatureAlgorithm, signatureValue }
      final certSeq = _readAsn1Element(certDer, 0);
      if (certSeq == null || certDer[0] != 0x30) return null;

      // tbsCertificate ::= SEQUENCE { ... }
      final tbsOffset = certSeq.contentStart;
      final tbsSeq = _readAsn1Element(certDer, tbsOffset);
      if (tbsSeq == null || certDer[tbsOffset] != 0x30) return null;

      int cursor = tbsSeq.contentStart;
      final tbsEnd = tbsSeq.nextOffset;

      // Campo 0 opcional: [0] EXPLICIT Version (tag 0xA0)
      if (cursor < tbsEnd && certDer[cursor] == 0xA0) {
        final ver = _readAsn1Element(certDer, cursor);
        if (ver == null) return null;
        cursor = ver.nextOffset;
      }

      // Pula: serialNumber, signature, issuer, validity, subject (5 elementos)
      for (int i = 0; i < 5; i++) {
        if (cursor >= tbsEnd) return null;
        final elem = _readAsn1Element(certDer, cursor);
        if (elem == null) return null;
        cursor = elem.nextOffset;
      }

      // Próximo elemento é subjectPublicKeyInfo (SEQUENCE)
      if (cursor >= tbsEnd) return null;
      final spki = _readAsn1Element(certDer, cursor);
      if (spki == null || certDer[cursor] != 0x30) return null;

      return Uint8List.sublistView(certDer, cursor, spki.nextOffset);
    } catch (_) {
      return null;
    }
  }

  static ({int contentStart, int nextOffset})? _readAsn1Element(Uint8List data, int offset) {
    if (offset + 2 > data.length) return null;
    int pos = offset + 1;
    final firstLen = data[pos++];
    int length;
    if ((firstLen & 0x80) == 0) {
      length = firstLen;
    } else {
      final numBytes = firstLen & 0x7F;
      if (numBytes == 0 || numBytes > 4 || pos + numBytes > data.length) return null;
      length = 0;
      for (int i = 0; i < numBytes; i++) {
        length = (length << 8) | data[pos++];
      }
    }
    final nextOffset = pos + length;
    if (nextOffset > data.length) return null;
    return (contentStart: pos, nextOffset: nextOffset);
  }

  /// Verifica se o certificado apresentado corresponde a algum pin SPKI SHA-256 configurado.
  static bool verifyCertificatePin(X509Certificate cert) {
    if (_pinnedSpkiHashes.isEmpty) return true;

    final spkiBytes = _extractSpkiDer(cert.der);
    if (spkiBytes == null) return false;

    final spkiDigest = sha256.convert(spkiBytes);
    final spkiHex = spkiDigest.toString().toLowerCase();
    final spkiB64 = base64Encode(spkiDigest.bytes);

    return _pinnedSpkiHashes.any(
      (pin) => pin.toLowerCase() == spkiHex || pin == spkiB64,
    );
  }

  /// Retorna a instância singleton do HttpClient configurado com Pinning SPKI SHA-256
  static HttpClient getClient() {
    if (_clientInstance != null) return _clientInstance!;

    // Quando há pins SPKI configurados, desabilita trusted roots automáticos para forçar
    // a validação via badCertificateCallback mesmo contra CAs instaladas no dispositivo.
    final hasConfiguredPins = _pinnedSpkiHashes.isNotEmpty;
    final context = SecurityContext(withTrustedRoots: !hasConfiguredPins);

    final client = HttpClient(context: context)
      ..connectionTimeout = const Duration(seconds: 15)
      ..idleTimeout = const Duration(seconds: 30);

    client.badCertificateCallback = (X509Certificate cert, String host, int port) {
      // Em desenvolvimento local (localhost / 127.0.0.1 / 10.0.2.2), permite dev local sem quebrar
      if (!strictPinningEnabled && _isLocalDevHost(host)) {
        return true;
      }

      if (hasConfiguredPins) {
        return verifyCertificatePin(cert);
      }

      // Sem pins configurados no build: confia apenas na cadeia padrão do SO (já validada se withTrustedRoots: true)
      return false;
    };

    _clientInstance = client;
    return _clientInstance!;
  }

  /// Requisição GET binária com deserialização de Protocol Buffers
  static Future<T> getProtobuf<T>({
    required Uri url,
    required T Function(List<int> bytes) fromBuffer,
    Map<String, String>? headers,
  }) async {
    final client = getClient();
    final request = await client.getUrl(url);

    // Headers de negociação binária e segurança
    request.headers.set(HttpHeaders.acceptHeader, 'application/x-protobuf');
    request.headers.set('X-Client-Platform', 'flutter-impeller');
    headers?.forEach((key, value) {
      request.headers.set(key, value);
    });

    final response = await request.close();

    if (response.statusCode != HttpStatus.ok) {
      throw HttpException(
        'Falha na requisição Protobuf: HTTP ${response.statusCode}',
        uri: url,
      );
    }

    final bytesBuilder = BytesBuilder(copy: false);
    await for (final chunk in response) {
      bytesBuilder.add(chunk);
    }

    final rawBytes = bytesBuilder.takeBytes();
    // Deserialização direta de alta velocidade
    return fromBuffer(rawBytes);
  }
}
