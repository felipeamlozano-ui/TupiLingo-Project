# Knowledge Graph Data Repositories

## Overview
Implements the Knowledge Graph V2 repository using an in-memory seeded graph and `SubgraphExtractor` for neighborhood queries.

## Interface
- `KnowledgeGraphV2RepositoryImpl` (`knowledge_graph_v2_repository_impl.dart`): Implements `KnowledgeGraphV2Repository`.
  - `KnowledgeGraphV2RepositoryImpl({SubgraphExtractor? extractor})`
  - `getNode(String nodeId)` -> `Future<KGNodeV2?>`
  - `getNodesByType(KGNodeType type, {int? variantId})` -> `Future<List<KGNodeV2>>`
  - `getLocalizedSubgraph(String centerNodeId, {int maxRadius = 2})` -> `Future<SubgraphV2>`
  - `syncGraph({int? variantId})` -> `Future<void>`

## Invariants
- Seeds sample Tupi nodes and edges via `_initSampleGraph()` on construction.
- `getNodesByType` preserves nodes matching `type` and filters by `variantId` only when both the argument and `node.variantId` are non-null.

## Side Effects
- Maintains internal `_nodes` map and `_edges` list in memory; `syncGraph` is currently an async stub with no network I/O.

## Verification
- Run: `flutter test`
