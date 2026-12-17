# Adaptive Leveling Domain Entities

## Overview
Defines immutable value objects representing a learner's multi-dimensional cognitive profile, item difficulty target windows, and per-node knowledge tracing state.

## Interface
- `CognitiveProfile` (`cognitive_profile.dart`): Tracks eight mastery dimensions (`vocabulary`, `grammar`, `listening`, `reading`, `cultural`, `mythology`, `morphology`, `speed`), `userId`, `variantId`, and `updatedAt`. Exposes `CognitiveProfile.initial(...)`, `overallMastery`, `copyWith(...)`, `toJson()`, and `CognitiveProfile.fromJson(...)`.
- `DifficultyTarget` (`difficulty_target.dart`): Represents an Item Response Theory (IRT) difficulty window (`targetTheta`, `standardError`, `minDifficultyB`, `maxDifficultyB`, `targetDiscriminationA`, `sessionGoal`). Exposes `DifficultyTarget.fromTheta(double theta, {String sessionGoal = 'adaptive'})`.
- `KnowledgeStateType` (`knowledge_state.dart`): Enum `{ unknown, exposed, recognized, learning, retained, mastered, decaying, forgotten }`.
- `KnowledgeState` (`knowledge_state.dart`): Tracks `nodeId`, `state`, `pMastery`, `totalExposures`, `correctResponses`, `consecutiveStreak`, `lastReviewedAt`, and `halfLifeDays`. Exposes `copyWith(...)`, `toJson()`, and `KnowledgeState.fromJson(...)`.

## Invariants
- All eight skill dimensions in `CognitiveProfile` and `pMastery` in `KnowledgeState` are clamped to `[0.0, 1.0]` when copied.
- `DifficultyTarget.fromTheta` constrains `targetTheta` to `[-3.0, 3.0]` and adjusts `[minDifficultyB, maxDifficultyB]` bounds based on `sessionGoal` (`'reinforce'`, `'challenge'`, or `'adaptive'`).

## Side Effects
- None. Pure immutable domain models and serialization helpers.

## Verification
- Run: `flutter test`
