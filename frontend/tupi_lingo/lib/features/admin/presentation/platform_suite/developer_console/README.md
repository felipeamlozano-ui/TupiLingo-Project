# Developer Console

## Overview
Provides the tabbed Developer Console screen (`DeveloperConsoleScreen`) for inspecting LiveOps service health, telemetry observatory metrics, world-engine parameters, crash intelligence, feature flags, and Zero-Leak encrypted logs.

## Interface
- `DeveloperConsoleScreen` (`developer_console_screen.dart`): `ConsumerStatefulWidget` coordinating overview loading, enclave unlock gating, flag toggling, and encrypted log decryption.
- Subdirectories:
  - [./widgets/README.md](./widgets/README.md) - Tab panels (`LiveOpsTab`, `ObservatoryTab`, `WorldEngineTab`, `FeatureFlagsTab`, `CrashIntelTab`, `ZeroLeakLogsTab`) and `SecurityGateDialog`.

## Invariants
- Privileged actions (toggling feature flags and viewing decrypted logs) require an unlocked `DeveloperEnclaveSession.instance` authorized via `SecurityGateDialog`.
- Falls back to baseline service/feature-flag lists if `/api/v1/platform/overview/` is unreachable within 4 seconds.

## Side Effects
- Subscribes to `DeveloperEnclaveSession.instance.isUnlockedNotifier` and `remainingSecondsNotifier` (and unsubscribes on `dispose`).
- Performs HTTP `GET` to `/api/v1/platform/overview/`, `POST` via `ApiClient` to `/api/v1/platform/flags/toggle/`, locks `DeveloperEnclaveSession.instance` on user confirmation, opens dialogs, and displays `SnackBar` notifications.

## Verification
- Run: `flutter test`
