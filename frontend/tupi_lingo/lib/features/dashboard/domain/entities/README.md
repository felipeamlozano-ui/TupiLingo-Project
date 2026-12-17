# Dashboard Domain Entities

## Overview
Defines immutable domain entities representing user XP history, vocabulary category mastery, and aggregate progress statistics.

## Interface
- `DailyXpData` (`user_progress_stats.dart`): Daily activity snapshot (`dayName`, `dayIndex` 0–6, `xp`, `lessonsCompleted`, `studyTimeMin`).
- `CategoryMastery` (`user_progress_stats.dart`): Per-category word mastery (`category`, `icon`, `masteredWords`, `totalWords`, and `percentage` getter).
- `UserProgressStats` (`user_progress_stats.dart`): Aggregate KPIs (`totalXp`, `streakDays`, `maiorStreak`, `completedLessons`, `totalLessons`, `totalWords`, `accuracyGeral`, `tempoTotalMinutos`, `isEmptyState`, `weeklyActivity`, `categoryMasteries`, and `overallProgressPercentage` getter).

## Invariants
- `CategoryMastery.percentage` and `UserProgressStats.overallProgressPercentage` guard against division by zero and clamp ratios to `[0.0, 1.0]`.

## Side Effects
- None. Pure immutable domain entities.

## Verification
- Run: `flutter test`
