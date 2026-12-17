# Adaptive SRS Presentation Providers

## Overview
Provides Riverpod dependency injection for the SRS repository, review scheduler, and pending contextual review session queries.

## Interface
- `adaptiveSRSRepositoryProvider` (`adaptive_srs_provider.dart`): `Provider<AdaptiveSRSRepository>` returning `AdaptiveSRSRepositoryImpl`.
- `adaptiveReviewSchedulerProvider` (`adaptive_srs_provider.dart`): `Provider<AdaptiveReviewScheduler>`.
- `pendingContextualReviewsProvider` (`adaptive_srs_provider.dart`): `FutureProvider.family<List<ContextualReviewSession>, String>` fetching pending sessions for a `userId`.

## Invariants
- `pendingContextualReviewsProvider` delegates directly to `adaptiveSRSRepositoryProvider.getPendingSessions(userId)`.

## Side Effects
- Watches `adaptiveSRSRepositoryProvider` and performs async repository lookups when read.

## Verification
- Run: `flutter test`
