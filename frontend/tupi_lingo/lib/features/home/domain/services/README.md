# Home Domain Services

## Overview
Implements pure domain rules governing strict sequential lesson unlocking, milestone chest eligibility, and chapter progress calculation.

## Interface
- `ProgressionDomainService` (`progression_domain_service.dart`):
  - `isLessonAccessible({required int lessonId, required List<int> allOrderedLessonIds, required Set<int> completedLessonIds})` -> `bool`
  - `isChestUnlocked({required List<int> chapterLessonIds, required Set<int> completedLessonIds, int requiredLessonsCount = 2})` -> `bool`
  - `calculateChapterProgress({required int totalLessons, required int completedLessons})` -> `double`

## Invariants
- The first lesson in `allOrderedLessonIds` is always accessible; subsequent lessons require either prior completion or completion of the immediately preceding lesson.
- `isChestUnlocked` requires the first `min(chapterLessonIds.length, requiredLessonsCount)` chapter lessons to be in `completedLessonIds`.
- `calculateChapterProgress` returns `0.0` when `totalLessons <= 0` and clamps ratios to `[0.0, 1.0]`.

## Side Effects
- None. Pure stateless domain service.

## Verification
- Run: `flutter test`
