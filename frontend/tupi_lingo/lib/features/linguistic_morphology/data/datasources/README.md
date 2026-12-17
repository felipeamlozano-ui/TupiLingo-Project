# Linguistic Morphology Data Datasources

## Overview
Provides local in-memory canonical Old Tupi morphological rules/cache and remote Supabase persistence for rules, word analyses, and morphological families.

## Interface
- `MorphologyRuleLocalDataSource`:
  - `List<MorphologicalRule> getRules({int? variantId})`
  - `MorphologicalAnalysis? getAnalysis(String wordLabel, {int? variantId})`
  - `Future<void> saveAnalysis(MorphologicalAnalysis analysis)`
  - `MorphologicalFamily? getFamily(String rootSurface, {int? variantId})`
  - `Future<void> saveRules(List<MorphologicalRule> rules)`
- `MorphologyRuleRemoteDataSource`:
  - `MorphologyRuleRemoteDataSource([SupabaseClient? supabase])`
  - `Future<List<MorphologicalRule>> fetchRules({int? variantId})`
  - `Future<MorphologicalAnalysis?> fetchAnalysis(String wordLabel, {int? variantId})`
  - `Future<MorphologicalFamily?> fetchFamily(String rootSurface, {int? variantId})`

## Invariants
- `MorphologyRuleLocalDataSource` is seeded with canonical Old Tupi rules (`_canonicalOldTupiRules`) so offline rule lookups always succeed.
- `MorphologyRuleRemoteDataSource` gracefully returns empty lists or `null` when Supabase is uninitialized or network calls fail.

## Side Effects
- `MorphologyRuleLocalDataSource` mutates in-memory rule, analysis, and family caches.
- `MorphologyRuleRemoteDataSource` queries Supabase tables `morphology_rules`, `morphological_analyses`, and `morphological_families`.

## Verification
- Run: `flutter test`
