# Semantic Search Data Datasources

## Overview
Provides the in-memory local vocabulary index with trie-based autocomplete and the remote Supabase dictionary datasource.

## Interface
- `SearchLocalIndex`:
  - `final AutocompleteEngine autocompleteEngine`
  - `List<SearchResult> getCatalog({int? variantId})`
  - `void addWord(SearchResult item)`
  - `SearchFacets getFacets({int? variantId})`
- `SearchRemoteDataSource`:
  - `SearchRemoteDataSource([SupabaseClient? supabase])`
  - `Future<List<SearchResult>> fetchDictionary({int? variantId})`

## Invariants
- `SearchLocalIndex` initializes a canonical catalog (`_initCanonicalCatalog`) and populates `autocompleteEngine` on creation.
- `SearchRemoteDataSource` queries `trilha_conteudolicao` (up to 100 rows) and returns an empty list if Supabase is unavailable or errors.

## Side Effects
- `SearchLocalIndex.addWord` mutates the in-memory `_catalog` and `autocompleteEngine` trie.
- `SearchRemoteDataSource.fetchDictionary` executes a Supabase `SELECT` query against `trilha_conteudolicao`.

## Verification
- Run: `flutter test`
