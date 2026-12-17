# Knowledge Graph Domain Entities

## Overview
Defines the immutable node and edge entities (and typed enums) for Knowledge Graph V2.

## Interface
- `KGNodeType` (`kg_node_v2.dart`): Enum `{ lexical, grammar, culture, mythology, territory }` with `static KGNodeType fromString(String val)`.
- `KGNodeV2` (`kg_node_v2.dart`): Immutable node (`id`, `label`, `nodeType`, `variantId`, `translationPt`, `morphologyRoot`, `ipa`, `semanticEmbedding`, `attributes`) with `fromJson` / `toJson`.
- `KGEdgeType` (`kg_edge_v2.dart`): Enum `{ prerequisite, cluster, morphology, cognate, culturalContext }` with `static KGEdgeType fromString(String val)`.
- `KGEdgeV2` (`kg_edge_v2.dart`): Immutable edge (`id`, `sourceNodeId`, `targetNodeId`, `edgeType`, `weight` default `1.0`) with `fromJson` / `toJson`.

## Invariants
- `KGNodeType.fromString` and `KGEdgeType.fromString` normalize case/whitespace and fall back safely to default enum values on unrecognized inputs.
- Edge `weight` represents normalized connection strength in `[0.0, 1.0]`.

## Side Effects
- None. Pure immutable domain entities and JSON mappers.

## Verification
- Run: `flutter test`
