# Linguistic Morphology Domain Services

## Overview
Pure linguistic engines for decomposing Tupi words into morphemes, validating affix structure, estimating difficulty, generating derivations, explaining analyses, and measuring morphological similarity.

## Interface
- `MorphologyParser`: `MorphologicalAnalysis parse(String word, {int? variantId})`.
- `MorphologyValidator` & `MorphologyValidationResult`: `MorphologyValidationResult isValidStructure(String word, {int? variantId})`.
- `MorphologyExplanationEngine`: `String explain(String word, {int? variantId})` and `String formatAnalysis(MorphologicalAnalysis analysis)`.
- `MorphologySimilarityEngine`: `double calculateSimilarity(String wordA, String wordB, {int? variantId})` and `double calculateAnalysisSimilarity(...)`.
- `MorphologicalDifficultyEstimator`: `double estimateDifficulty(MorphologicalAnalysis analysis)`.
- `MorphologyGenerator`: `String derive(String root, MorphologicalRule rule)`.

## Invariants
- Similarity and difficulty scores are bounded normalized values (`0.0..1.0`).
- `MorphologyParser` falls back to built-in `_defaultRules` when no custom rule list is injected.

## Side Effects
- None (pure deterministic computation over strings and `MorphologicalRule`/`MorphologicalAnalysis` models).

## Verification
- Run: `flutter test`
