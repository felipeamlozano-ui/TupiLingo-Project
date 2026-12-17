# Phonology Domain Entities

## Overview
Defines core phonological value types representing Tupi phonemes and their articulatory classifications.

## Interface
- `PhonemeClass`: Enum (`vowel`, `consonant`, `semivowel`, `nasal`).
- `Phoneme`: Immutable entity (`ipaSymbol`, `grapheme`, `phonemeClass`, `articulatoryDescription`, `isNasal`) with `toString()` formatted as `/$ipaSymbol/`.

## Invariants
- `Phoneme` instances are immutable (`const` constructor).

## Side Effects
- None (pure domain entity definitions).

## Verification
- Run: `flutter test`
