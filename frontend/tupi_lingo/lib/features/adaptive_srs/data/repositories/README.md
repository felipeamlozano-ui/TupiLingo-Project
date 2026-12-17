# Adaptive SRS Data Repositories

## Overview
Implements the in-memory repository for storing, retrieving, and completing contextual spaced-repetition review sessions per user.

## Interface
- `AdaptiveSRSRepositoryImpl` (`adaptive_srs_repository_impl.dart`): Implements `AdaptiveSRSRepository` using an in-memory map keyed by `userId`.
  - `getPendingSessions(String userId)` -> `Future<List<ContextualReviewSession>>`
  - `saveSessions(String userId, List<ContextualReviewSession> sessions)` -> `Future<void>`
  - `completeSession(String userId, String sessionId)` -> `Future<void>`

## Invariants
- `getPendingSessions` filters out sessions where `isCompleted` is true.
- `completeSession` marks the matching `sessionId` as `isCompleted: true` via `copyWith` while preserving all other sessions for that user.

## Side Effects
- Mutates the internal `_userSessions` in-memory map; no network or disk persistence is performed.

## Verification
- Run: `flutter test`
