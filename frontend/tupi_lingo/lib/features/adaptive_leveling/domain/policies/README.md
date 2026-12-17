# Adaptive Leveling Domain Policies

## Overview
Encapsulates temporal memory-decay rules and Ebbinghaus forgetting-curve transitions for learner knowledge states.

## Interface
- `MasteryTransitionPolicy` (`mastery_transition_policy.dart`):
  - `checkTemporalDecay(KnowledgeState current, DateTime now)` -> `KnowledgeState`
  - `computeNewHalfLife({required double currentHalfLife, required bool isCorrect, required double pMastery})` -> `double`

## Invariants
- States of type `unknown` or `forgotten`, or states within their `halfLifeDays` window, are returned unchanged by `checkTemporalDecay`.
- Retrievability $R = 2^{-\Delta t / S}$ below `0.35` transitions the state to `KnowledgeStateType.forgotten` and scales `pMastery` by `0.60` (clamped to `[0.10, 1.0]`); retrievability below `0.65` on a `mastered` state transitions it to `KnowledgeStateType.decaying`.
- `computeNewHalfLife` clamps positive recall growth to `[1.0, 365.0]` days and halves stability on lapse with a minimum floor of `1.0` day.

## Side Effects
- None. Pure deterministic domain policy functions.

## Verification
- Run: `flutter test`
