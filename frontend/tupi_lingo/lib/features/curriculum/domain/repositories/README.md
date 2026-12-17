# Curriculum Domain Repositories

## Overview
Defines the abstract persistence contract for querying curriculum nodes and tracking per-user completion.

## Interface
- `CurriculumRepository` (`curriculum_repository.dart`):
  - `getNodesByTerritory(String territoryId)` -> `Future<List<CurriculumNode>>`
  - `getNodeById(String nodeId)` -> `Future<CurriculumNode?>`
  - `markNodeCompleted(String userId, String nodeId)` -> `Future<void>`
  - `getCompletedNodeIds(String userId)` -> `Future<Set<String>>`

## Invariants
- Abstracts curriculum storage away from domain engines and Riverpod providers.

## Side Effects
- None (abstract interface only).

## Verification
- Run: `flutter test`
