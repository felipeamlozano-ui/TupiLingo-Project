# Linguistic Morphology Domain Entities

## Overview
Core immutable domain models representing Tupi morphemes, compound words, morphological analyses, families, and affixation rules.

## Interface
- `Morpheme`: (`id`, `surface`, `type`, `meaning`, `function`, `variantId`, `allomorphs`) with `fromJson`, `toJson`, value equality.
- `CompoundWord`: (`id`, `surface`, `components`, `combinedMeaning`, `type`).
- `MorphologicalAnalysis`: (`wordLabel`, `rootSurface`, `morphemes`, `confidence`, `explanationPt`, `variantId`) with getters `prefixes`, `suffixes`, `roots`, `fromJson`, `toJson`.
- `MorphologicalFamily`: (`rootSurface`, `sharedMeaningPt`, `variantId`, `memberWords`) with `fromJson`, `toJson`.
- `MorphologicalRule`: (`id`, `morphemeSurface`, `morphemeType`, `morphologicalFunction`, `meaningPt`, `allomorphs`, `sourceReference`, `confidence`, `variantId`) with `fromJson`, `toJson`.

## Invariants
- All entities are immutable value models; `MorphologicalAnalysis.prefixes`, `suffixes`, and `roots` filter `morphemes` by `MorphemeType`.
- `Morpheme` equality (`==` and `hashCode`) is determined by `(id, surface, type)`.

## Side Effects
- None (pure domain entity models and JSON serialization).

## Verification
- Run: `flutter test`
