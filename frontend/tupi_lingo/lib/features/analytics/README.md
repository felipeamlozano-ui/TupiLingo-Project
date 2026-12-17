# Analytics Feature

## Overview
Provides deterministic A/B experiment variant assignment and in-memory analytics event logging.

## Interface
- `ABExperimentEngine` (`analytics_service.dart`):
  - `assignVariant({required String experimentId, required String userId, List<String> variants = const ['control', 'treatment_a']})` -> `String`
- `AnalyticsService` (`analytics_service.dart`): Singleton (`AnalyticsService.instance`).
  - `loggedEvents` -> `List<Map<String, dynamic>>` (unmodifiable view)
  - `logEvent(String eventName, {Map<String, dynamic>? parameters})` -> `void`
  - `clear()` -> `void`

## Invariants
- `ABExperimentEngine.assignVariant` returns `'control'` when `variants` is empty, `variants.first` when `userId` is empty, and otherwise hashes `'$experimentId:$userId'` deterministically modulo `variants.length`.
- `AnalyticsService.loggedEvents` returns an unmodifiable snapshot of recorded event maps.

## Side Effects
- `AnalyticsService.logEvent` appends to an in-memory list and emits `debugPrint` logs when `kDebugMode` is true.

## Verification
- Run: `flutter test`
