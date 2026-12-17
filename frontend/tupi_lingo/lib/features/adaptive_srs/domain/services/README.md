# Adaptive SRS Domain Services

## Overview
Computes memory retrievability and batches due knowledge items into thematic contextual review sessions.

## Interface
- `AdaptiveReviewScheduler` (`adaptive_review_scheduler.dart`):
  - `static const double targetRecallProbability = 0.85`
  - `computeRetrievability({required DateTime lastReviewedAt, required double halfLifeDays, DateTime? currentTime})` -> `double`
  - `findItemsDueForReview(List<KnowledgeState> allStates, {DateTime? currentTime})` -> `List<KnowledgeState>`
  - `planThematicSessions({required List<KnowledgeState> dueItems, required Map<String, String> nodeToClusterMap, int maxItemsPerSession = 5})` -> `List<ContextualReviewSession>`

## Invariants
- `computeRetrievability` enforces minimums (`elapsedDays >= 0.01`, `halfLifeDays >= 0.1`) and clamps output $R = 2^{-\Delta t / S}$ to `[0.0, 1.0]`.
- `findItemsDueForReview` excludes `KnowledgeStateType.unknown` and selects items with `retrievability <= 0.85` or state `decaying` / `forgotten`.
- `planThematicSessions` groups items by cluster (`'geral'` fallback) and chunks each cluster to at most `maxItemsPerSession` items.

## Side Effects
- None. Pure domain scheduling logic (reads `DateTime.now()` when `currentTime` is omitted or creating `scheduledFor`).

## Verification
- Run: `flutter test`
