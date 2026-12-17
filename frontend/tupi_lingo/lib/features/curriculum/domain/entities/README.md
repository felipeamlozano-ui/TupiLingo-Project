# Curriculum Domain Entities

## Overview
Defines immutable curriculum graph nodes and their associated learning objectives.

## Interface
- `CurriculumNodeType` (`curriculum_node.dart`): Enum `{ territory, chapter, lesson, concept }`.
- `CurriculumNode` (`curriculum_node.dart`): Immutable node with `id`, `title`, `description`, `type`, `order`, `prerequisiteIds`, `requiredMasteryThreshold`, `isUnlocked`, `isCompleted`, and `xpReward`. Exposes `copyWith(...)`, `toJson()`, and `CurriculumNode.fromJson(...)`.
- `LearningObjective` (`learning_objective.dart`): Immutable objective linking `id`, `curriculumNodeId`, `description`, `targetConceptNodeId`, `targetMastery` (default `0.80`), and `isAchieved` (default `false`). Exposes `copyWith(...)`.

## Invariants
- `CurriculumNode` defaults to `order = 0`, `prerequisiteIds = const []`, `requiredMasteryThreshold = 0.65`, `isUnlocked = false`, `isCompleted = false`, and `xpReward = 50`.
- `LearningObjective.copyWith` preserves unmodified field values.

## Side Effects
- None. Pure immutable domain models and JSON serialization helpers.

## Verification
- Run: `flutter test`
