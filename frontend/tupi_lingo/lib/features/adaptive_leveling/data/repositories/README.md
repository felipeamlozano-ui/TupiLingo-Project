# Adaptive Leveling Data Repositories

## Overview
Provides the concrete repository implementation for storing and retrieving learner cognitive profiles and node-level knowledge states in memory.

## Interface
- `AdaptiveLevelingRepositoryImpl` (`adaptive_leveling_repository_impl.dart`): Implements `AdaptiveLevelingRepository` using in-memory maps keyed by `userId:variantId` and `userId:nodeId`.
  - `getCognitiveProfile({required String userId, required int variantId})` -> `Future<CognitiveProfile>`
  - `saveCognitiveProfile(CognitiveProfile profile)` -> `Future<void>`
  - `getKnowledgeState({required String userId, required String nodeId})` -> `Future<KnowledgeState?>`
  - `saveKnowledgeState({required String userId, required KnowledgeState state})` -> `Future<void>`
  - `getDecayingKnowledgeStates({required String userId, required int variantId})` -> `Future<List<KnowledgeState>>`

## Invariants
- Missing cognitive profiles are lazily initialized via `CognitiveProfile.initial(userId: userId, variantId: variantId)` and cached before returning.
- `getDecayingKnowledgeStates` returns states whose status is `KnowledgeStateType.decaying` or `KnowledgeStateType.forgotten` matching the `userId:` cache key prefix.

## Side Effects
- Mutates internal in-memory `_profileCache` and `_stateCache` maps; no network or disk I/O is performed in this implementation.

## Verification
- Run: `flutter test`
