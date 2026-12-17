# Security Console

## Overview
Provides the Security Operations Center (SOC) console screen displaying presence metrics, backend connectivity diagnostics, Merkle-chain audit logs, privacy compliance checks, and encryption posture.

## Interface
- `SecurityConsoleScreen` (`security_console_screen.dart`): `ConsumerStatefulWidget` implementing a multi-tab security dashboard (SOC, Audit Trail, Privacy, Encryption).

## Invariants
- Periodically polls presence and platform overview data every 10 seconds while mounted and cancels `_refreshTimer` on `dispose`.
- Formats ephemeral verification seals and displays `MerkleChainValid` and Zero-PII status indicators based on backend overview responses.

## Side Effects
- Sends periodic `POST` requests to `/api/v1/platform/presence/ping/` and `GET` requests (4s timeout) to `/api/v1/platform/overview/`.
- Reads device locale/permission state via `DevicePermissionsAndLocaleService`.

## Verification
- Run: `flutter test`
