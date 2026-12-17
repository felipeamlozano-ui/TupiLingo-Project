# Home Domain Entities

## Overview
Defines domain-layer progression entities for milestone chest rewards on the learning trail.

## Interface
- `ChestRewardEntity` (`trail_progression_entity.dart`): Immutable entity with `milestoneIndex`, `status` (`'bloqueado'`, `'disponivel'`, `'concluido'`), `unlocked`, `collected`, `recompensaXp`, `recompensaConchas`, and `afterLessonNumber`.

## Invariants
- Represents chest reward unlock/collection state independently of presentation widgets.

## Side Effects
- None. Pure immutable domain entity.

## Verification
- Run: `flutter test`
