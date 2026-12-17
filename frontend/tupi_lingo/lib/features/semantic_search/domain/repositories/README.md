# Semantic Search Domain Repositories

## Overview
Defines the repository contract for executing multi-axis vocabulary search, prefix autocomplete, facet listing, and index updates.

## Interface
- `SearchIndexRepository` (abstract class):
  - `Future<List<SearchResult>> search(SearchQuery query)`
  - `List<MapEntry<String, String>> getSuggestions(String prefix, {int limit = 8})`
  - `Future<SearchFacets> getFacets({int? variantId})`
  - `Future<void> indexWord(SearchResult item)`
  - `Future<void> syncIndex({int? variantId})`

## Invariants
- Abstracts indexing and remote dictionary sync details away from domain/application consumers.

## Side Effects
- None (abstract interface only).

## Verification
- Run: `flutter test`
