# Lesson Presentation

## Overview
Orchestrates the full lesson playback experience, including vocabulary cards, interactive exercises, answer verification, offline queuing, and completion rewards.

## Interface
- `LessonPlayerScreen`: `StatefulWidget` taking `required int licaoId` to fetch and execute a lesson sequence.
- Subdirectories:
  - [./widgets/README.md](./widgets/README.md) - Lesson exercise UI widgets.

## Invariants
- Lesson completion requires finishing all steps or exiting early; offline completion is queued via `LessonOutboxService` when network requests fail.
- Returns completion data (`Map` or `true`) when popping back to the trail map after completion.

## Side Effects
- Calls backend lesson/verification/completion endpoints via `ApiClient` (`GET` and `POST`) and reads/writes response cache in `ApiCacheManager`.
- Enqueues offline lesson completions in `LessonOutboxService` and notifies dashboard/progression state.
- Plays audio feedback (`AudioManager.instance.playCorrect`, `playIncorrect`, `playChestReward`), opens bottom sheets/dialogs, and navigates to `/welcome` on auth failure.

## Verification
- Run: `flutter test`
