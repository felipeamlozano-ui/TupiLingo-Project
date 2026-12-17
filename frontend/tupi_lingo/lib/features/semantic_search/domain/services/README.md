# Semantic Search Domain Services

## Overview
Implements trie-based prefix autocomplete, multi-axis semantic search (lexical, translation, morphological, phonetic, cultural), and Levenshtein similarity ranking.

## Interface
- `AutocompleteEngine`: Trie supporting `insert`, `insertAll`, `suggest(String prefix, {int limit = 8})`, and `clear`.
- `SemanticSearchEngine`: `List<SearchResult> executeSearch(SearchQuery query, List<SearchResult> catalog)` combining `MorphologyParser`, `MorphologySimilarityEngine`, and `SimilarityRankingEngine`.
- `SimilarityRankingEngine`: `rankAndDeduplicate(List<SearchResult> candidates, {int limit = 20})` and `computeTextScore(String query, String target)`.

## Invariants
- `rankAndDeduplicate` deduplicates candidates by word/entry identity, keeps the highest-scoring match per item, sorts descending by `score`, and enforces `limit`.
- `AutocompleteEngine.suggest` caps returned entries at `limit`.

## Side Effects
- `AutocompleteEngine.insert`, `insertAll`, and `clear` mutate the engine's internal trie structure; `SemanticSearchEngine` and `SimilarityRankingEngine` are pure.

## Verification
- Run: `flutter test`
