# Semantic Search Data Repositories

## Overview
Implements `SearchIndexRepository` by uniting local catalog indexing, remote Supabase synchronization, and the multi-axis `SemanticSearchEngine`.

## Interface
- `SearchIndexRepositoryImpl` (implements `SearchIndexRepository`):
  - `Future<List<SearchResult>> search(SearchQuery query)`
  - `List<MapEntry<String, String>> getSuggestions(String prefix, {int limit = 8})`
  - `Future<SearchFacets> getFacets({int? variantId})`
  - `Future<void> indexWord(SearchResult item)`
  - `Future<void> syncIndex({int? variantId})`

## Invariants
- `search` executes `SemanticSearchEngine.executeSearch` against the local catalog (with optional remote sync) and handles offline state gracefully.
- `getSuggestions` delegates synchronously to the local `AutocompleteEngine` trie.

## Side Effects
- `syncIndex` fetches remote terms from `SearchRemoteDataSource` and inserts them into `SearchLocalIndex`.

## Verification
- Run: `flutter test`
