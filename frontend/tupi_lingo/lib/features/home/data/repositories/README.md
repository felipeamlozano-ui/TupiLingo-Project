# Home Data Repositories

## Overview
Provides the chapter-gated Tupi vocabulary bank consumed by the Practice tab and flashcard sessions.

## Interface
- `VocabularyBankItem` (`trail_vocabulary_repository.dart`): Immutable entry (`tupi`, `pt`, `pronuncia`, `cat`, `capituloNumero`, `licaoNumero`) with `toMap()` -> `Map<String, String>`.
- `TrailVocabularyRepository` (`trail_vocabulary_repository.dart`):
  - `static List<VocabularyBankItem> getUnlockedVocabulary(int highestChapterReached)`

## Invariants
- `getUnlockedVocabulary` returns only vocabulary items whose `capituloNumero <= highestChapterReached` (never leaking future-chapter vocabulary).

## Side Effects
- None. Pure static lookup over an in-memory vocabulary catalog.

## Verification
- Run: `flutter test`
