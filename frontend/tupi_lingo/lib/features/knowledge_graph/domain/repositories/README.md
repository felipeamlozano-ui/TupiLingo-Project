# Knowledge Graph Domain Repositories

## Overview
Defines the abstract contract for querying Knowledge Graph V2 nodes, extracting localized subgraphs, and synchronizing variant graphs.

## Interface
- `KnowledgeGraphV2Repository` (`knowledge_graph_v2_repository.dart`):
  - `getNode(String nodeId)` -> `Future<KGNodeV2?>`
  - `getNodesByType(KGNodeType type, {int? variantId})` -> `Future<List<KGNodeV2>>`
  - `getLocalizedSubgraph(String centerNodeId, {int maxRadius = 2})` -> `Future<SubgraphV2>`
  - `syncGraph({int? variantId})` -> `Future<void>`

## Invariants
- Decouples graph traversal consumers and Riverpod providers from concrete local or remote storage backends.

## Side Effects
- None (abstract interface only).

## Verification
- Run: `flutter test`
