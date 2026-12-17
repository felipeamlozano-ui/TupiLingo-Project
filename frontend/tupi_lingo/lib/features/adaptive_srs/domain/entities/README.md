# Adaptive SRS Domain Entities

## Overview
Defines the domain entity representing a thematically grouped spaced-repetition review session.

## Interface
- `ContextualReviewSession` (`contextual_review_session.dart`): Immutable model with `id`, `clusterId`, `clusterTheme`, `targetNodeIds`, `scheduledFor`, and `isCompleted` (default `false`).
  - `copyWith({String? id, String? clusterId, String? clusterTheme, List<String>? targetNodeIds, DateTime? scheduledFor, bool? isCompleted})` -> `ContextualReviewSession`

## Invariants
- `targetNodeIds` and `scheduledFor` are required at construction; `copyWith` preserves unmodified fields.

## Side Effects
- None. Pure immutable domain entity.

## Verification
- Run: `flutter test`
