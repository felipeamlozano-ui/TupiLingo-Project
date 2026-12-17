# Linguistic Morphology Application Providers

## Overview
Exposes Riverpod dependency injection providers for morphology parsing, validation, explanation, similarity scoring, difficulty estimation, derivation, and async analysis/family queries.

## Interface
- `morphologyRepositoryProvider`: `Provider<MorphologyRuleRepository>` returning `MorphologyRuleRepositoryImpl`.
- `morphologyParserProvider`: `Provider<MorphologyParser>`.
- `morphologyValidatorProvider`: `Provider<MorphologyValidator>`.
- `morphologyExplanationEngineProvider`: `Provider<MorphologyExplanationEngine>`.
- `morphologySimilarityEngineProvider`: `Provider<MorphologySimilarityEngine>`.
- `morphologicalDifficultyEstimatorProvider`: `Provider<MorphologicalDifficultyEstimator>`.
- `morphologyGeneratorProvider`: `Provider<MorphologyGenerator>`.
- `wordMorphologyAnalysisProvider`: `FutureProvider.family` resolving `MorphologicalAnalysis` for a word/variant.
- `morphologicalFamilyProvider`: `FutureProvider.family` resolving `MorphologicalFamily` for a root/variant.

## Invariants
- All domain service providers depend on `morphologyParserProvider` where parsing is required and share a consistent rule configuration.
- `wordMorphologyAnalysisProvider` and `morphologicalFamilyProvider` delegate persistence/lookup to `morphologyRepositoryProvider`.

## Side Effects
- Reading `wordMorphologyAnalysisProvider` or `morphologicalFamilyProvider` triggers asynchronous repository/Supabase lookups when not cached locally.

## Verification
- Run: `flutter test`
