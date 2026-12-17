# Dashboard Data Models

## Overview
Provides JSON deserialization models extending dashboard domain entities.

## Interface
- `UserProgressStatsModel` (`user_progress_stats_model.dart`): Extends `UserProgressStats`.
  - `UserProgressStatsModel.fromJson(Map<String, dynamic> json)`

## Invariants
- Falls back to an empty 7-day Monday–Sunday week skeleton (`_emptyWeekDays`) when weekly activity data is absent in JSON.

## Side Effects
- None. Pure JSON-to-domain mapping model.

## Verification
- Run: `flutter test`
