# Adaptive SRS Domain Repositories

## Overview
Defines the abstract persistence contract for managing user contextual spaced-repetition review sessions.

## Interface
- `AdaptiveSRSRepository` (`adaptive_srs_repository.dart`):
  - `getPendingSessions(String userId)` -> `Future<List<ContextualReviewSession>>`
  - `saveSessions(String userId, List<ContextualReviewSession> sessions)` -> `Future<void>`
  - `completeSession(String userId, String sessionId)` -> `Future<void>`

## Invariants
- Decouples the SRS scheduler and Riverpod providers from concrete storage backends.

## Side Effects
- None (abstract contract only).

## Verification
- Run: `flutter test`
