# Cultural Narrative Feature

## Overview
Provides the historical and cultural storytelling engine that maps curriculum progression triggers to curated Tupi cultural episodes.

## Interface
- `NarrativeTriggerType` (`cultural_narrative_engine.dart`): Enum `{ territoryUnlock, lessonComplete, bossCleared }`.
- `NarrativeNode` (`cultural_narrative_engine.dart`): Immutable `@immutable` episode model with `id`, `title`, `bodyPt`, `historicalYear`, `characterName`, `triggerType`, and `triggerReferenceId`.
- `CulturalNarrativeEngine` (`cultural_narrative_engine.dart`):
  - `checkTrigger({required NarrativeTriggerType type, required String referenceId})` -> `NarrativeNode?`

## Invariants
- Seeded on construction with curated episodes (`ep_tamoios` on `territoryUnlock` `'terr_guanabara'`, `ep_arariboia` on `lessonComplete` `'licao_historia_1'`).
- `checkTrigger` returns the first matching episode for `(type, referenceId)` or `null` if none match.

## Side Effects
- None. In-memory episode catalog and pure lookup method.

## Verification
- Run: `flutter test`
