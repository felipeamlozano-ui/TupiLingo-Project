# Feature Flags Domain Entities

## Overview
Defines the immutable `FeatureFlag` model with deterministic rollout evaluation and the canonical `FlagIds` registry.

## Interface
- `FeatureFlag` (`feature_flag.dart`): `@immutable` entity with `id`, `isEnabled`, `rolloutPercent`, `experimentId`, `description`, `pillar` (default `'P1'`), and `updatedAt`.
  - `isActiveFor(String? userId)` -> `bool`
  - `FeatureFlag.fromJson(Map<String, dynamic> json)` / `toJson()` / `copyWith(...)`
- `FlagIds` (`flag_ids.dart`): `abstract final class` defining constant flag IDs (`morphologyEngineV1`, `phonologyEngineV1`, `evolutionEngineV1`, `semanticSearchV1`, `sceneGraphV1`, `worldStreamingV1`, `ecsV2`, `adaptiveRenderingV1`, `runtimeOrchestratorV1`, `kgV2Embeddings`, `curriculumGraphV2`, `culturalNarrativeV1`, `truthLayerV1`, `promptBuilderV3`, `semanticDiversityV2`, `otelFullStack`, `abTestingV1`, `performanceBenchmarkV1`, `customThemesEnabled`) and `allFlags`.

## Invariants
- `FeatureFlag.isActiveFor(userId)` returns `false` if `!isEnabled`, `true` if `rolloutPercent >= 100` or `<= 0`, `false` if `userId` is null/empty for partial rollouts, and otherwise evaluates `(hash('$id:$userId') % 100) < rolloutPercent` deterministically.

## Side Effects
- None. Pure immutable domain entities and string constants.

## Verification
- Run: `flutter test`
