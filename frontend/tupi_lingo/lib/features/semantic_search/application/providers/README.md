# Semantic Search Application Providers

## Overview
Exposes Riverpod dependency injection and family providers for executing multi-axis semantic search, autocomplete suggestions, and search facets.

## Interface
- `searchRepositoryProvider`: `Provider<SearchIndexRepository>` returning `SearchIndexRepositoryImpl`.
- `semanticSearchEngineProvider`: `Provider<SemanticSearchEngine>`.
- `autocompleteSuggestionsProvider`: `Provider.family` returning prefix suggestions from `searchRepositoryProvider`.
- `searchResultsProvider`: `FutureProvider.family` executing `SearchQuery` against `searchRepositoryProvider`.
- `searchFacetsProvider`: `FutureProvider.family` resolving `SearchFacets` for an optional variant.

## Invariants
- All search, autocomplete, and facet queries flow through `searchRepositoryProvider`.

## Side Effects
- Evaluating `searchResultsProvider` or `searchFacetsProvider` may trigger asynchronous Supabase dictionary queries via `SearchIndexRepositoryImpl`.

## Verification
- Run: `flutter test`
