# Curriculum Presentation Providers

## Overview
Exposes Riverpod providers wiring the curriculum repository, prerequisite engine, and territory-level curriculum unlock computation.

## Interface
- `curriculumRepositoryProvider` (`curriculum_provider.dart`): `Provider<CurriculumRepository>` returning `CurriculumRepositoryImpl`.
- `prerequisiteEngineProvider` (`curriculum_provider.dart`): `Provider<PrerequisiteEngine>`.
- `territoryCurriculumProvider` (`curriculum_provider.dart`): `FutureProvider.family<List<CurriculumNode>, ({String territoryId, String userId, Map<String, double> masteryMap})>`.

## Invariants
- `territoryCurriculumProvider` topologically sorts territory nodes via `PrerequisiteEngine.topologicalSort` before computing each node's `isCompleted` and `isUnlocked` flags.

## Side Effects
- Reads async node and completion lists from `curriculumRepositoryProvider` when evaluated.

## Verification
- Run: `flutter test`
