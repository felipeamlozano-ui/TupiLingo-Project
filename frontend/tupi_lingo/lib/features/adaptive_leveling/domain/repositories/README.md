# Adaptive Leveling Domain Repositories

## Overview
Defines the abstract persistence contract for loading and saving learner cognitive profiles and node-level knowledge states.

## Interface
- `AdaptiveLevelingRepository` (`adaptive_leveling_repository.dart`):
  - `getCognitiveProfile({required String userId, required int variantId})` -> `Future<CognitiveProfile>`
  - `saveCognitiveProfile(CognitiveProfile profile)` -> `Future<void>`
  - `getKnowledgeState({required String userId, required String nodeId})` -> `Future<KnowledgeState?>`
  - `saveKnowledgeState({required String userId, required KnowledgeState state})` -> `Future<void>`
  - `getDecayingKnowledgeStates({required String userId, required int variantId})` -> `Future<List<KnowledgeState>>`

## Invariants
- Contract decouples domain services and Riverpod notifiers from concrete storage or network implementations.

## Side Effects
- None (abstract interface only).

## Verification
- Run: `flutter test`
