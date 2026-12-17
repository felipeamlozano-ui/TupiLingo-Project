# Linguistic Morphology Domain Value Objects

## Overview
Strongly typed enums and string parsers categorizing Tupi compound composition, morpheme positions, and grammatical/semantic affix functions.

## Interface
- `CompoundType`: enum (`additive`, `subordinate`, `coordinative`) with `static CompoundType fromString(String value)`.
- `MorphemeType`: enum (`root`, `prefix`, `suffix`, `infix`, `particle`) with `displayName` getter and `static MorphemeType fromString(String value)`.
- `MorphologicalFunction`: enum (`agentive`, `locative`, `diminutive`, `augmentative`, `nominalizer`, `causativizer`, `tense`, `negation`, `reciprocal`, `relational`, `aspect`, `other`) with `static MorphologicalFunction fromString(String value)`.

## Invariants
- All `fromString` factories normalize case/whitespace and accept both English and Portuguese terms, falling back safely to a default enum member.

## Side Effects
- None (pure value types).

## Verification
- Run: `flutter test`
