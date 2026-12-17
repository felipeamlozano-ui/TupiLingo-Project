# Knowledge Graph Domain Services

## Overview
Implements multi-hop graph traversal (BFS) and radius-bounded localized subgraph extraction over Knowledge Graph V2.

## Interface
- `GraphTraversalEngine` (`graph_traversal_engine.dart`):
  - `bfs({required String startNodeId, required Map<String, KGNodeV2> nodes, required List<KGEdgeV2> edges, int maxDepth = 2, Set<KGEdgeType>? allowedEdgeTypes})` -> `List<KGNodeV2>`
- `SubgraphV2` (`subgraph_extractor.dart`): Container holding `Map<String, KGNodeV2> nodes` and `List<KGEdgeV2> edges`.
- `SubgraphExtractor` (`subgraph_extractor.dart`):
  - `SubgraphExtractor({GraphTraversalEngine? traversal})`
  - `extract({required String centerNodeId, required Map<String, KGNodeV2> allNodes, required List<KGEdgeV2> allEdges, int maxRadius = 2})` -> `SubgraphV2`

## Invariants
- `GraphTraversalEngine.bfs` returns an empty list if `startNodeId` is absent from `nodes`, treats edges as undirected for semantic neighborhood traversal, and avoids revisiting nodes via a `visited` set.
- `SubgraphExtractor.extract` includes `centerNodeId` (if present in `allNodes`), all nodes discovered within `maxRadius` hops, and only edges whose both endpoints belong to the extracted `nodeMap`.

## Side Effects
- None. Pure deterministic graph algorithms.

## Verification
- Run: `flutter test`
