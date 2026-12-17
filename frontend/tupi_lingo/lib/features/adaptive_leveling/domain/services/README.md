# Adaptive Leveling Domain Services

## Overview
Implements Item Response Theory (IRT 3PL) difficulty planning and Bayesian Knowledge Tracing (BKT) mastery inference services.

## Interface
- `DifficultyPlanner` (`difficulty_planner.dart`):
  - `computeProbability({required double theta, required double difficultyB, double discriminationA = 1.0, double pseudoGuessingC = 0.20})` -> `double`
  - `computeTargetDifficulty(CognitiveProfile profile, {String sessionGoal = 'adaptive'})` -> `DifficultyTarget`
  - `scoreItemSuitability({required double theta, required double itemDifficultyB, double itemDiscriminationA = 1.0, double targetSuccessProb = 0.75})` -> `double`
- `KnowledgeTracingEngine` (`knowledge_tracing_engine.dart`):
  - `KnowledgeTracingEngine({this.defaultPInit = 0.15, this.defaultPTransit = 0.25, this.defaultPGuess = 0.20, this.defaultPSlip = 0.10})`
  - `updatePosterior({required double priorL, required bool isCorrect, double? pGuess, double? pSlip, double? pTransit})` -> `double`
  - `evaluateTransition({required KnowledgeStateType currentState, required double pMastery, required int exposures, required int consecutiveStreak})` -> `KnowledgeStateType`

## Invariants
- `DifficultyPlanner.computeProbability` clamps the logistic exponent to `[-20.0, 20.0]` to prevent floating-point overflow; `scoreItemSuitability` returns values clamped to `[0.0, 1.0]`.
- `KnowledgeTracingEngine.updatePosterior` clamps `priorL` to `[0.001, 0.999]` and returns posterior mastery clamped to `[0.0, 1.0]`.
- `evaluateTransition` requires `pMastery >= 0.85`, `exposures >= 3`, and `consecutiveStreak >= 2` to reach `KnowledgeStateType.mastered`.

## Side Effects
- None. Pure stateless mathematical computation services.

## Verification
- Run: `flutter test`
