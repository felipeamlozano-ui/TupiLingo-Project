# Platform Suite Shared Widgets

## Overview
Provides reusable glassmorphic navigation and telemetry display primitives shared across the Platform Suite consoles.

## Interface
- `GlassSidebar` (`glass_sidebar.dart`): Navigation rail widget with `selectedIndex`, `onDestinationSelected`, `onBackToApp`, and optional `width` (default `260`).
- `MetricCard` (`metric_card.dart`): KPI display card with `title`, `value`, `icon`, optional `subtitle`, `accentColor`, `trend`, `isPositiveTrend`, and `onTap`.
- `StatusBadge` (`status_badge.dart`): Status pill widget with `label`, `color`, `hasDot`, and convenience factories:
  - `StatusBadge.healthy({String label = 'HEALTHY'})`
  - `StatusBadge.degraded({String label = 'DEGRADED'})`
  - `StatusBadge.outage({String label = 'OUTAGE'})`
  - `StatusBadge.draft({String label = 'DRAFT'})`
  - `StatusBadge.published({String label = 'PUBLISHED'})`

## Invariants
- All three widgets are stateless presentation components driven purely by constructor arguments.

## Side Effects
- None directly; invokes caller-provided callbacks (`onDestinationSelected`, `onBackToApp`, `onTap`).

## Verification
- Run: `flutter test`
