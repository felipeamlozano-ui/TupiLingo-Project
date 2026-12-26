/// Converts standard Tupi orthography into canonical IPA representations (ADR-007)
/// and tokenizes strictly against the closed 37-symbol `tokens.txt` RC2 vocabulary.
///
/// Encoding convention shared with Python (`rc2_tokens.py`) and `sherpa-onnx`:
/// **`bos_eos_nopad`** (`[1] + ids + [2]`, `add_blank=false`).
class IPAConverter {
  /// Exact mirror of `06_Releases/RC1_clean/tokens.txt` (37 symbols, IDs 0..36).
  static const List<String> rc2Tokens = <String>[
    '_', '^', '\$', ' ', 'a', 'd', 'e', 'f', 'i', 'j', 'k', 'l', 'm', 'n',
    'o', 'p', 'r̃', 's', 't', 'u', 'v', 'w', 'ã', 'ĩ', 'ũ', 'ɡ', 'ɡʷ', 'ɨ',
    'ɲ', 'ɾ', 'ʃ', 'ʔ', 'β', 'ᵐb', 'ᵑɡ', 'ẽ', 'ⁿd',
  ];

  static const int padId = 0;
  static const int bosId = 1;
  static const int eosId = 2;
  static const int spaceId = 3;

  static final Map<String, int> rc2TokenToId = <String, int>{
    for (int i = 0; i < rc2Tokens.length; i++) rc2Tokens[i]: i,
  };

  static const Set<String> _graphemeVowels = <String>{
    'a', 'e', 'i', 'o', 'u', 'á', 'é', 'í', 'ó', 'ú',
    'â', 'ê', 'ô', 'ã', 'ẽ', 'ĩ', 'õ', 'ũ',
  };

  static const Set<String> _frontVowelsOrth = <String>{
    'e', 'i', 'é', 'í', 'ê', 'ẽ', 'ĩ',
  };

  static const Map<String, String> _stressMap = <String, String>{
    'á': 'a', 'é': 'e', 'í': 'i', 'ó': 'o', 'ú': 'u',
    'ý': 'ɨ', 'â': 'a', 'ê': 'e', 'ô': 'o',
  };

  static const Map<String, String> _tildeMap = <String, String>{
    'ã': 'ã',
    'ẽ': 'ẽ',
    'ĩ': 'ĩ',
    'õ': 'o', // tokens.txt does not contain õ
    'ũ': 'ũ',
    'ỹ': 'ɨ', // tokens.txt does not contain ɨ̃
    'ŷ': 'ɨ',
  };

  static const Set<String> _nasalVowels = <String>{'ã', 'ẽ', 'ĩ', 'ũ'};

  static final RegExp _edgePunctRe = RegExp(
    r'^[.,!?;:…"\x27()\[\]{}«»—–\-/\\]+|[.,!?;:…"\x27()\[\]{}«»—–\-/\\]+$',
  );

  static String _normalizeCombining(String input) {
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

  static bool _isAlphaOrApostrophe(String ch) {
    if (ch == "'") return true;
    final int code = ch.codeUnitAt(0);
    // ASCII letters, Latin-1/Extended-A/B, and Latin Extended Additional (e.g. ẽ, ỹ, ŷ).
    return (code >= 0x61 && code <= 0x7A) ||
        (code >= 0xC0 && code <= 0x24F) ||
        (code >= 0x1E00 && code <= 0x1EFF) ||
        ch == 'ɡ';
  }

  static bool _isVowelOrY(String ch) =>
      _graphemeVowels.contains(ch) || ch == 'y' || ch == 'ŷ' || ch == 'ỹ';

  List<String> _wordToTtsTokens(String rawWord) {
    String w = _normalizeCombining(rawWord.toLowerCase())
        .replaceAll('’', "'")
        .replaceAll('\u02bc', "'")
        .replaceAll('`', "'")
        .replaceAll('´', "'")
        .replaceAll('-', '');
    w = w.replaceAll(_edgePunctRe, '');
    if (w.isEmpty) return <String>[];

    final List<String> units = <String>[];
    final int n = w.length;
    int i = 0;
    while (i < n) {
      final String ch = w[i];
      if (!_isAlphaOrApostrophe(ch)) {
        i += 1;
        continue;
      }
      if (ch == "'") {
        units.add('ʔ');
        i += 1;
        continue;
      }

      if (w.startsWith('ngu', i) && i + 3 < n && _isVowelOrY(w[i + 3])) {
        units.addAll(const <String>['ᵑɡ', 'w']);
        i += 3;
        continue;
      }
      if (w.startsWith('ngû', i)) {
        units.addAll(const <String>['ᵑɡ', 'w']);
        i += 3;
        continue;
      }
      if ((w.startsWith('qû', i) || w.startsWith('kû', i) || w.startsWith('kw', i)) &&
          i + 2 < n &&
          _isVowelOrY(w[i + 2])) {
        units.addAll(const <String>['k', 'w']);
        i += 2;
        continue;
      }
      if (w.startsWith('qu', i) && i + 2 < n) {
        final String nxt = w[i + 2];
        if (_frontVowelsOrth.contains(nxt)) {
          units.add('k');
          i += 2;
          continue;
        }
        if (_isVowelOrY(nxt)) {
          units.addAll(const <String>['k', 'w']);
          i += 2;
          continue;
        }
      }
      if (w.startsWith('ku', i) && i + 2 < n && _isVowelOrY(w[i + 2])) {
        units.addAll(const <String>['k', 'w']);
        i += 2;
        continue;
      }
      if ((w.startsWith('gû', i) || w.startsWith('gw', i)) &&
          i + 2 < n &&
          _isVowelOrY(w[i + 2])) {
        units.add('ɡʷ');
        i += 2;
        continue;
      }
      if (w.startsWith('gu', i) && i + 2 < n) {
        final String nxt = w[i + 2];
        if (const <String>{
          'a', 'á', 'â', 'ã', 'o', 'ó', 'ô', 'õ', 'y', 'ý', 'ŷ', 'ỹ',
        }.contains(nxt)) {
          units.add('ɡʷ');
          i += 2;
          continue;
        }
        if (_frontVowelsOrth.contains(nxt)) {
          units.add('ɡ');
          i += 2;
          continue;
        }
      }
      if (w.startsWith('mb', i)) {
        units.add('ᵐb');
        i += 2;
        continue;
      }
      if (w.startsWith('nd', i)) {
        units.add('ⁿd');
        i += 2;
        continue;
      }
      if (w.startsWith('ng', i)) {
        units.add('ᵑɡ');
        i += 2;
        continue;
      }
      if (w.startsWith('nh', i)) {
        units.add('ɲ');
        i += 2;
        continue;
      }
      if (w.startsWith('ch', i)) {
        units.add('ʃ');
        i += 2;
        continue;
      }
      if (w.startsWith('ss', i)) {
        units.add('s');
        i += 2;
        continue;
      }
      if (w.startsWith('rr', i)) {
        units.add('ɾ');
        i += 2;
        continue;
      }

      if (ch == 'ŷ' || ch == 'ỹ' || ch == 'ý') {
        units.add('ɨ');
        i += 1;
        continue;
      }
      if (ch == 'y') {
        final String prevCh = i > 0 ? w[i - 1] : '';
        final String nextCh = i + 1 < n ? w[i + 1] : '';
        if (_graphemeVowels.contains(nextCh)) {
          units.add('j');
        } else if (_graphemeVowels.contains(prevCh) &&
            !(i >= 2 && (w.substring(i - 2, i) == 'gu' || w.substring(i - 2, i) == 'qu'))) {
          units.add('j');
        } else {
          units.add('ɨ');
        }
        i += 1;
        continue;
      }
      if (ch == 'î' || ch == 'j') {
        units.add('j');
        i += 1;
        continue;
      }
      if (ch == 'û' || ch == 'w') {
        units.add('w');
        i += 1;
        continue;
      }
      final String? stressed = _stressMap[ch];
      if (stressed != null) {
        units.add(stressed);
        i += 1;
        continue;
      }
      final String? tilde = _tildeMap[ch];
      if (tilde != null) {
        units.add(tilde);
        i += 1;
        continue;
      }

      if (ch == 'b') {
        units.add('β');
      } else if (ch == 'ñ') {
        units.add('ɲ');
      } else if (ch == 'x') {
        units.add('ʃ');
      } else if (ch == 'ç') {
        units.add('s');
      } else if (ch == 'c') {
        final String nextCh = i + 1 < n ? w[i + 1] : '';
        units.add(_frontVowelsOrth.contains(nextCh) ? 's' : 'k');
      } else if (ch == 'g') {
        units.add('ɡ');
      } else if (ch == 'r') {
        units.add('ɾ');
      } else if (ch == 'z') {
        units.add('s');
      } else if (ch == 'h') {
        // Isolated h does not exist in tokens.txt (nh/ch already handled above).
      } else {
        units.add(ch);
      }
      i += 1;
    }

    // Nasal harmony: flap ɾ in nasal syllable onset or after nasal vowel -> r̃.
    for (int idx = 0; idx < units.length; idx++) {
      if (units[idx] == 'ɾ') {
        final bool prevN = idx > 0 && _nasalVowels.contains(units[idx - 1]);
        final bool nextN = idx + 1 < units.length && _nasalVowels.contains(units[idx + 1]);
        if (prevN || nextN) {
          units[idx] = 'r̃';
        }
      }
    }

    return units.where(rc2TokenToId.containsKey).toList(growable: false);
  }

  /// Tokenizes [tupiText] into closed `tokens.txt` symbols preserving single `" "` between words.
  List<String> tokenizeForTts(String tupiText) {
    if (tupiText.trim().isEmpty) return <String>[];
    final List<String> words = _normalizeCombining(tupiText)
        .trim()
        .split(RegExp(r'\s+'))
        .where((String w) => w.isNotEmpty)
        .toList(growable: false);

    final List<String> out = <String>[];
    for (final String word in words) {
      final List<String> wt = _wordToTtsTokens(word);
      if (wt.isEmpty) continue;
      if (out.isNotEmpty) out.add(' ');
      out.addAll(wt);
    }
    return out;
  }

  /// Encodes [tupiText] into RC2 token IDs using **`bos_eos_nopad`** (`[1] + ids + [2]`).
  List<int> encodeForTtsIds(String tupiText, {bool addBosEos = true}) {
    final List<String> toks = tokenizeForTts(tupiText);
    final List<int> ids = <int>[
      for (final String t in toks) rc2TokenToId[t]!,
    ];
    if (addBosEos) {
      return <int>[bosId, ...ids, eosId];
    }
    return ids;
  }

  /// Converts [tupiText] into an International Phonetic Alphabet (IPA) transcript.
  String convertToIPA(String tupiText) {
    final List<String> toks = tokenizeForTts(tupiText);
    if (toks.isEmpty) return '';
    return '/${toks.join()}/';
  }
}

/// Computes phonetic distance based on IPA string comparison.
class PhoneticSimilarityEngine {
  final IPAConverter converter;

  PhoneticSimilarityEngine({IPAConverter? converter})
      : converter = converter ?? IPAConverter();

  /// Computes phonetic similarity score in range [0.0, 1.0].
  double calculatePhoneticSimilarity(String wordA, String wordB) {
    final ipaA = converter.convertToIPA(wordA).replaceAll('/', '');
    final ipaB = converter.convertToIPA(wordB).replaceAll('/', '');

    if (ipaA == ipaB) return 1.0;

    final distance = _levenshtein(ipaA, ipaB);
    final maxLen = ipaA.length > ipaB.length ? ipaA.length : ipaB.length;
    if (maxLen == 0) return 0.0;

    final ratio = 1.0 - (distance / maxLen);
    return ratio.clamp(0.0, 1.0);
  }

  int _levenshtein(String s1, String s2) {
    if (s1 == s2) return 0;
    if (s1.isEmpty) return s2.length;
    if (s2.isEmpty) return s1.length;

    List<int> v0 = List<int>.generate(s2.length + 1, (i) => i);
    List<int> v1 = List<int>.filled(s2.length + 1, 0);

    for (int i = 0; i < s1.length; i++) {
      v1[0] = i + 1;
      for (int j = 0; j < s2.length; j++) {
        int cost = (s1[i] == s2[j]) ? 0 : 1;
        v1[j + 1] = (v1[j] + 1 < v0[j + 1] + 1)
            ? (v1[j] + 1 < v0[j] + cost ? v1[j] + 1 : v0[j] + cost)
            : (v0[j + 1] + 1 < v0[j] + cost ? v0[j + 1] + 1 : v0[j] + cost);
      }
      for (int j = 0; j <= s2.length; j++) {
        v0[j] = v1[j];
      }
    }
    return v1[s2.length];
  }
}
