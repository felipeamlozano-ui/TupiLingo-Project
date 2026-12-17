# Core Security

## Overview
Client-side cryptography, secure credential storage, Supabase session mirroring, device integrity checks, and timed developer enclave unlock management.

## Interface
- `CryptoEngine` (`crypto_engine.dart`, `CryptoEngine.instance`): `init()`, `encryptAesGcm(String)`, `decryptAesGcm(String)`, `signHmacSha256(String)`, `verifyHmacSha256(String, String)`, `signOutboxLesson(...)`, `generateNonce()`.
- `SecureVault` (`secure_vault.dart`): `keyAccessToken`, `keyRefreshToken`, `keySessionSecret`, `writeSecret`, `readSecret`, `deleteSecret`, `wipeAllSecrets()` backed by `FlutterSecureStorage`.
- `SessionManager` (`session_manager.dart`, `SessionManager.instance`): `saveSession`, `clearSession`, `getCachedRefreshToken`, `getCachedAccessToken`, `restoreSessionFromCache`, `getValidAccessToken`, `validateAndRefreshSession`.
- `SecurityGuard` (`security_guard.dart`), `SecurityThreatLevel`, `SecurityReport`: `auditDeviceIntegrity()`, `enforcePolicy(SecurityReport)`, conditional platform check `checkPlatformRootAndJailbreak` (`security_checker_io.dart` / `security_checker_web.dart`).
- `DeveloperEnclaveSession` (`developer_enclave_session.dart`, `DeveloperEnclaveSession.instance`): `kSessionDurationSeconds` (1800s), `isUnlocked`, `sessionToken`, `remainingSeconds`, `formattedRemaining`, `init()`, `unlock(String, {durationSeconds})`, `lock()`.

## Invariants
- AES-256-GCM ciphertexts are prefixed with `AES256GCM_V1:` and derive master/HMAC keys stored in `SecureVault`.
- `SecurityGuard.enforcePolicy` wipes all secrets in `SecureVault` when a report indicates a compromised device.
- `DeveloperEnclaveSession` automatically locks after `kSessionDurationSeconds` (30 minutes) via a 1s countdown timer and clears enclave secrets on lock.

## Side Effects
- Reads/writes encrypted storage (`FlutterSecureStorage` / Android `EncryptedSharedPreferences`) and `SharedPreferences`.
- Calls `Supabase.instance.client.auth` (`setSession`, `refreshSession`, `getUser`) in `SessionManager`.
- Sends lock notification HTTP POST (2s timeout) in `DeveloperEnclaveSession.lock()`.
- Runs `Timer.periodic` while the developer enclave session is unlocked and writes security events to `AppLogger`.

## Verification
- Run: `flutter analyze lib/core/security/`
