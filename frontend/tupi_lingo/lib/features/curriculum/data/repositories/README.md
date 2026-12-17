# Curriculum Data Repositories

## Overview
Implements the in-memory repository storing curriculum nodes and per-user node completion records.

## Interface
- `CurriculumRepositoryImpl` (`curriculum_repository_impl.dart`): Implements `CurriculumRepository`, seeding a default curriculum graph on construction.
  - `getNodesByTerritory(String territoryId)` -> `Future<List<CurriculumNode>>`
  - `getNodeById(String nodeId)` -> `Future<CurriculumNode?>`
  - `markNodeCompleted(String userId, String nodeId)` -> `Future<void>`
  - `getCompletedNodeIds(String userId)` -> `Future<Set<String>>`

## Invariants
- `getCompletedNodeIds` returns an unmodifiable `Set<String>` (empty set when the user has no recorded completions).
- Seeds default curriculum nodes on instantiation via `_seedDefaultCurriculum()`.

## Side Effects
- Mutates the internal `_completedNodesByUser` in-memory map when `markNodeCompleted` is called; no network or disk persistence.

## Verification
- Run: `flutter test`
