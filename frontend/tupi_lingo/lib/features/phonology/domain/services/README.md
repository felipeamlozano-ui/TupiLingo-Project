# Phonology Domain Services

## Overview
Provides grapheme-to-IPA transcription and phonetic similarity scoring for Old Tupi and related Tupi-Guarani orthographies.

## Interface
- `IPAConverter`:
  - `String convertToIPA(String tupiText)` - converts orthographic Tupi text (nasal vowels, digraphs like `nh`/`mb`/`nd`/`ng`, glottal stop `'`, palatal `x`/`j`) into IPA strings.
- `PhoneticSimilarityEngine`:
  - `final IPAConverter converter`
  - `double calculatePhoneticSimilarity(String wordA, String wordB)` - computes normalized `[0.0, 1.0]` similarity over IPA representations using Levenshtein distance.

## Invariants
- `calculatePhoneticSimilarity` returns a clamped score in `[0.0, 1.0]` (`1.0` for identical IPA strings).
- `convertToIPA` normalizes input case and preserves word boundaries.

## Side Effects
- None (pure deterministic string transformation and distance calculation).

## Verification
- Run: `flutter test`
