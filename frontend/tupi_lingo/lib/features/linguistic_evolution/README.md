# Linguistic Evolution

## Overview
Models the historical diachronic tree of Tupi-Guarani languages and traces evolutionary ancestry from Proto-Tupi to modern variants.

## Interface
- `EvolutionNode`: Immutable value object (`id`, `name`, `approximateYear`, `geographicRegion`, `description`, `isLiving`).
- `EvolutionEdge`: Immutable directed historical link (`sourceId`, `targetId`, `relationship`).
- `LanguageTreeEngine`: Initializes the historical Tupi language graph (`_initHistoricalTree`) and exposes `List<EvolutionNode> traceAncestry(String nodeId)`.

## Invariants
- `traceAncestry(nodeId)` returns an empty list if `nodeId` is unknown and walks parent edges safely without cycles back to the root node.
- Graph data is statically initialized in memory on construction.

## Side Effects
- None (pure in-memory graph construction and traversal).

## Verification
- Run: `flutter test`
