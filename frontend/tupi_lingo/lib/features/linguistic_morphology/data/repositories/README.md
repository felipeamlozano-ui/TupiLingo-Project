# Linguistic Morphology Data Repositories

## Overview
Implements `MorphologyRuleRepository` by combining `MorphologyRuleLocalDataSource` with `MorphologyRuleRemoteDataSource` synchronization.

## Interface
- `MorphologyRuleRepositoryImpl` (implements `MorphologyRuleRepository`):
  - `Future<List<MorphologicalRule>> getRules({int? variantId})`
  - `Future<MorphologicalAnalysis?> getAnalysis(String wordLabel, {int? variantId})`
  - `Future<void> saveAnalysis(MorphologicalAnalysis analysis)`
  - `Future<MorphologicalFamily?> getFamily(String rootSurface, {int? variantId})`
  - `Future<void> syncRules({int? variantId})`

## Invariants
- Local datasource is checked first; remote results are persisted back to the local datasource when fetched.
- `getRules` and `syncRules` never throw on remote failure, preserving offline availability.

## Side Effects
- Reads and updates local in-memory cache and issues remote Supabase queries via `MorphologyRuleRemoteDataSource`.

## Verification
- Run: `flutter test`
