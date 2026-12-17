# Dashboard Data Repositories

## Overview
Implements the dashboard repository with an in-memory 30-second TTL cache and backend HTTP fetching.

## Interface
- `DashboardRepositoryImpl` (`dashboard_repository_impl.dart`): Implements `DashboardRepository`.
  - `static UserProgressStats? getCachedStats()`
  - `static void invalidateCache()`
  - `getUserProgressStats({bool forceRefresh = false})` -> `Future<UserProgressStats>`

## Invariants
- Returns `_cachedStats` immediately when `forceRefresh` is false and cache age is under 30 seconds (`_cacheTtl`).
- On network failure, returns stale `_cachedStats` if available rather than discarding previously loaded metrics.

## Side Effects
- Reads `dotenv.env['API_URL']` (default `http://127.0.0.1:8000`) and executes backend HTTP calls, mutating static `_cachedStats` and `_cacheTimestamp`.

## Verification
- Run: `flutter test`
