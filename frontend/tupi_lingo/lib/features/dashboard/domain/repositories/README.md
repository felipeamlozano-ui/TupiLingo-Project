# Dashboard Domain Repositories

## Overview
Defines the abstract contract for retrieving learner progress statistics for the dashboard.

## Interface
- `DashboardRepository` (`dashboard_repository.dart`):
  - `getUserProgressStats({bool forceRefresh = false})` -> `Future<UserProgressStats>`

## Invariants
- Decouples dashboard UI from caching and HTTP transport implementation details.

## Side Effects
- None (abstract interface only).

## Verification
- Run: `flutter test`
