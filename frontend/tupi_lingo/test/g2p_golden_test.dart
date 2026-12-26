import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:tupi_lingo/features/phonology/domain/services/ipa_converter.dart';

void main() {
  test('Dart IPAConverter matches Python RC2 golden cases 100% with 0 OOV', () {
    final File fixture = File('test/fixtures/g2p_golden_cases.json');
    expect(fixture.existsSync(), isTrue, reason: 'Golden fixture must exist');

    final Map<String, dynamic> payload =
        jsonDecode(fixture.readAsStringSync()) as Map<String, dynamic>;
    final List<dynamic> cases = payload['cases'] as List<dynamic>;
    expect(cases.length, greaterThanOrEqualTo(60));

    final IPAConverter converter = IPAConverter();
    for (final dynamic rawCase in cases) {
      final Map<String, dynamic> c = rawCase as Map<String, dynamic>;
      final String id = c['id'] as String;
      final String text = c['text_tupi'] as String;
      final List<String> expectedTokens =
          (c['expected_tokens'] as List<dynamic>).cast<String>();
      final List<int> expectedIds =
          (c['expected_ids_bos_eos_nopad'] as List<dynamic>).cast<int>();

      final List<String> actualTokens = converter.tokenizeForTts(text);
      final List<int> actualIds = converter.encodeForTtsIds(text);

      expect(actualTokens, expectedTokens, reason: 'Token mismatch on $id ($text)');
      expect(actualIds, expectedIds, reason: 'ID mismatch on $id ($text)');
      for (final String tok in actualTokens) {
        expect(
          IPAConverter.rc2TokenToId.containsKey(tok),
          isTrue,
          reason: 'OOV token "$tok" in $id ($text)',
        );
      }
      if (text.trim().split(RegExp(r'\s+')).length >= 2) {
        expect(actualTokens.contains(' '), isTrue, reason: 'Missing space in $id ($text)');
      }
    }
  });
}
