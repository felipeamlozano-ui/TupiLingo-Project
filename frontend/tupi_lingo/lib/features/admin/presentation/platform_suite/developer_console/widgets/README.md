# Developer Console Widgets

## Overview
Provides the tabbed UI panels, Zero-Leak encrypted log viewer, and OTP-based developer enclave security gate dialog for the Developer Console.

## Interface
- `LiveOpsTab` (`developer_console_tabs.dart`): Displays live service health cards from `TelemetryState` and `services`.
- `ObservatoryTab` (`developer_console_tabs.dart`): Displays FPS, memory, and thread gauge telemetry from `TelemetryState`.
- `WorldEngineTab` (`developer_console_tabs.dart`): Renders world-engine runtime parameters from `TelemetryState`.
- `FeatureFlagsTab` (`developer_console_tabs.dart`): Lists `featureFlags` with toggle controls gated by `isUnlocked`, `onRequestUnlock`, and `onToggleFlag`.
- `CrashIntelTab` (`developer_console_tabs.dart`): Displays crash intelligence entries from `crashes`.
- `SecurityGateDialog` (`security_gate_dialog.dart`): Static `show(BuildContext context, {required VoidCallback onAuthorized})` helper orchestrating OTP authorization for the developer enclave.
- `ZeroLeakLogsTab` (`zero_leak_logs_tab.dart`): Stateful viewer for local `EncryptedLogEntry` items and `serverAuditLogs` with filter chips (`ALL`, etc.), enclave countdown banner, clear, and refresh callbacks.

## Invariants
- `FeatureFlagsTab` and `ZeroLeakLogsTab` gate privileged actions and decrypted log visibility behind `isUnlocked`.
- `SecurityGateDialog` unlocks `DeveloperEnclaveSession.instance` only after server-side OTP verification succeeds.

## Side Effects
- `SecurityGateDialog` performs HTTP `POST` requests to `/api/v1/platform/auth/otp/request/` and `/api/v1/platform/auth/otp/verify/`, updates `DeveloperEnclaveSession.instance`, closes the dialog, and displays `SnackBar` notifications.
- `ZeroLeakLogsTab` listens to `DeveloperEnclaveSession.instance.remainingSecondsNotifier` and displays `SnackBar` feedback.

## Verification
- Run: `flutter test`
