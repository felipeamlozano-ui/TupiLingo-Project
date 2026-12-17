# Linguistic Morphology Domain Repositories

## Overview
Defines the repository contract for retrieving, caching, and synchronizing Tupi morphological rules, analyses, and word families.

## Interface
- `MorphologyRuleRepository` (abstract class):
  - `Future<List<MorphologicalRule>> getRules({int? variantId})`
  - `Future<MorphologicalAnalysis?> getAnalysis(String wordLabel, {int? variantId})`
  - `Future<void> saveAnalysis(MorphologicalAnalysis analysis)`
  - `Future<MorphologicalFamily?> getFamily(String rootSurface, {int? variantId})`
  - `Future<void> syncRules({int? variantId})`

## Invariants
- Interface is storage-agnostic and decouples domain/application consumers from local vs. Supabase data sources.

## Side Effects
- None (abstract contract only).

## Verification
- Run: `flutter test`
