# Knowledge Graph Application Providers

## Overview
Exposes Riverpod providers for the Knowledge Graph V2 repository, localized subgraph extraction, and typed node queries.

## Interface
- `knowledgeGraphV2RepositoryProvider` (`knowledge_graph_v2_provider.dart`): `Provider<KnowledgeGraphV2Repository>` backed by `KnowledgeGraphV2RepositoryImpl`.
- `localizedSubgraphProvider` (`knowledge_graph_v2_provider.dart`): `FutureProvider.family<SubgraphV2, String>` fetching a subgraph centered on `centerNodeId`.
- `nodesByTypeProvider` (`knowledge_graph_v2_provider.dart`): `FutureProvider.family<List<KGNodeV2>, KGNodeType>` fetching nodes filtered by `KGNodeType`.

## Invariants
- `localizedSubgraphProvider` and `nodesByTypeProvider` watch `knowledgeGraphV2RepositoryProvider` and forward default radius/variant arguments.

## Side Effects
- Triggers async repository reads (`getLocalizedSubgraph`, `getNodesByType`) when watched by UI or application consumers.

## Verification
- Run: `flutter test`
