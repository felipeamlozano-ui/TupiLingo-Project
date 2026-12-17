# Curriculum Domain Services

## Overview
Implements prerequisite unlock evaluation and topological ordering over curriculum DAGs.

## Interface
- `PrerequisiteEngine` (`prerequisite_engine.dart`):
  - `canUnlockNode({required CurriculumNode node, required Set<String> completedNodeIds, required Map<String, double> masteryByNode})` -> `bool`
  - `getAvailableNodes({required List<CurriculumNode> allNodes, required Set<String> completedNodeIds, required Map<String, double> masteryByNode})` -> `List<CurriculumNode>`
  - `topologicalSort(List<CurriculumNode> nodes)` -> `List<CurriculumNode>`

## Invariants
- Nodes with empty `prerequisiteIds` are unlocked by default; otherwise every prerequisite ID must either be in `completedNodeIds` or have `masteryByNode[prereqId] >= node.requiredMasteryThreshold`.
- `getAvailableNodes` always includes nodes already present in `completedNodeIds`.
- `topologicalSort` uses Kahn's algorithm over prerequisites present in the input node set.

## Side Effects
- None. Pure deterministic graph algorithms.

## Verification
- Run: `flutter test`
