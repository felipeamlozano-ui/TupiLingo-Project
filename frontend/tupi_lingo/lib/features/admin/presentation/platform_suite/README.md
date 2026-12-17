# Platform Suite

## Overview
Provides the unified shell (`PlatformSuiteShell`) hosting the Developer Console and Security Console behind a responsive sidebar/drawer layout.

## Interface
- `PlatformSuiteShell` (`platform_suite_shell.dart`): `StatefulWidget` accepting `int initialIndex = 0`, switching between `DeveloperConsoleScreen` (index `0`) and `SecurityConsoleScreen` (index `1`).
- Subdirectories:
  - [./developer_console/README.md](./developer_console/README.md) - LiveOps, telemetry observatory, world engine, feature flags, crash intel, and Zero-Leak logs.
  - [./security_console/README.md](./security_console/README.md) - SOC metrics, Merkle audit trail, privacy compliance, and encryption posture.
  - [./shared/README.md](./shared/README.md) - Reusable `GlassSidebar`, `MetricCard`, and `StatusBadge` UI components.

## Invariants
- Preserves child console state across destination switches via `IndexedStack`.
- Adapts navigation layout between persistent `GlassSidebar` on wide screens and a drawer on narrow screens.

## Side Effects
- Pops navigation back to the main app (`Navigator.of(context).pop()`) when exiting from the sidebar or mobile drawer.

## Verification
- Run: `flutter test`
