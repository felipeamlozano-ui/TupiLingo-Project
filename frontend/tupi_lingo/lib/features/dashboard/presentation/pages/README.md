# Dashboard Presentation Pages

## Overview
Implements the learner progress dashboard screen displaying KPI summaries, weekly XP charts, radar mastery charts, and vocabulary category progress.

## Interface
- `ProgressDashboardScreen` (`progress_dashboard_screen.dart`): `StatefulWidget` accepting an optional `DashboardRepository? repository`.

## Invariants
- Hydrates initial UI in 0ms from `DashboardRepositoryImpl.getCachedStats()` before triggering an async refresh.
- Subscribes to `AppProgressionNotifier.instance` on `initState` and unsubscribes on `dispose` so progress updates force-refresh dashboard metrics.

## Side Effects
- Invokes `DashboardRepository.getUserProgressStats`, registers a listener on `AppProgressionNotifier.instance`, and pops navigation via `Navigator.of(context).pop()`.

## Verification
- Run: `flutter test`
