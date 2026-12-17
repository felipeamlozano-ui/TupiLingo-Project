# Adaptive Leveling Presentation Providers

## Overview
Exposes Riverpod dependency injection providers and an `AsyncNotifier` that coordinates BKT updates, half-life policies, and cognitive profile persistence.

## Interface
- `adaptiveLevelingRepositoryProvider` (`adaptive_leveling_provider.dart`): `Provider<AdaptiveLevelingRepository>` backed by `AdaptiveLevelingRepositoryImpl`.
- `knowledgeTracingEngineProvider` (`adaptive_leveling_provider.dart`): `Provider<KnowledgeTracingEngine>`.
- `difficultyPlannerProvider` (`adaptive_leveling_provider.dart`): `Provider<DifficultyPlanner>`.
- `masteryTransitionPolicyProvider` (`adaptive_leveling_provider.dart`): `Provider<MasteryTransitionPolicy>`.
- `CognitiveProfileNotifier` (`adaptive_leveling_provider.dart`): `AsyncNotifier<CognitiveProfile>` scoped by `userId` and `variantId`.
  - `build()` -> `Future<CognitiveProfile>`
  - `recordResponse({required String nodeId, required String dimension, required bool isCorrect, double? latencySeconds})` -> `Future<void>`
- `cognitiveProfileNotifierProvider` (`adaptive_leveling_provider.dart`): `AsyncNotifierProvider.family<CognitiveProfileNotifier, CognitiveProfile, ({String userId, int variantId})>`.

## Invariants
- `recordResponse` is a no-op if `state.value` is null; otherwise it updates both node-level `KnowledgeState` (BKT posterior + half-life) and the targeted `CognitiveProfile` dimension (`+0.04` correct / `-0.02` incorrect, clamped to `[0.0, 1.0]`).

## Side Effects
- Writes updated `KnowledgeState` and `CognitiveProfile` to `AdaptiveLevelingRepository` and emits updated `AsyncValue.data` to Riverpod listeners.

## Verification
- Run: `flutter test`
