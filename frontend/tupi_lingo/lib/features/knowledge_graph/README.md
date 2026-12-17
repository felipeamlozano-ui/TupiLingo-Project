# Knowledge Graph Feature

## Overview
Models the semantic Knowledge Graph V2 connecting lexical, grammatical, cultural, mythological, and territorial concepts with BFS neighborhood traversal and localized subgraph extraction.

## Subdirectories & Boundaries
- `application`: [./application/README.md](./application/README.md) - Riverpod providers for repository access, localized subgraphs, and typed node queries.
- `data`: [./data/README.md](./data/README.md) - In-memory `KnowledgeGraphV2RepositoryImpl` seeded with sample nodes and edges.
- `domain`: [./domain/README.md](./domain/README.md) - `KGNodeV2`, `KGEdgeV2`, repository contract, `GraphTraversalEngine`, and `SubgraphExtractor`.
