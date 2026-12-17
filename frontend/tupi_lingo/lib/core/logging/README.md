# Core Logging

## Overview
Encrypted in-memory and persisted application logger (`app_logger.dart`) storing structured log entries protected by AES-256-GCM.

## Interface
- `LogLevel`: Enum `{ debug, info, warning, error, security }`.
- `EncryptedLogEntry`: Serializable record (`timestamp`, `level`, `tag`, `message`) with `toJson()` and `EncryptedLogEntry.fromJson(...)`.
- `AppLogger`: Singleton (`AppLogger.instance`).
  - `ValueNotifier<int> logChangeNotifier`: Emits increment notifications when logs change.
  - `Future<void> init()`: Restores and decrypts persisted logs from `SharedPreferences`.
  - `void seedDefaultLogs()`: Populates initial boot/enclave log entries when empty.
  - `static void d / i / w / e / sec(String tag, String message)`: Convenience static loggers for each `LogLevel`.
  - `Future<List<EncryptedLogEntry>> getDecryptedLogs([String? sessionToken])`: Returns decrypted log entries.
  - `Future<void> clearLogs()`: Clears in-memory and persisted logs.
  - `Future<void> flushToDisk()`: Encrypts and persists current log buffer.

## Invariants
- Log payload persistence uses `CryptoEngine.instance.encryptAesGcm` / `decryptAesGcm` so plaintext logs are not written directly to `SharedPreferences`.
- `logChangeNotifier` increments on log mutations to allow reactive UI viewers (e.g., developer enclave) to refresh.

## Side Effects
- Reads and writes encrypted payloads in `SharedPreferences`.
- Calls `CryptoEngine.instance` and prints diagnostics via `debugPrint` on persistence/decryption failures.

## Verification
- Run: `flutter analyze lib/core/logging/app_logger.dart`
