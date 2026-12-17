# lib

## Overview
Main Dart source tree for the TupiLingo Flutter application, containing the application entrypoint (`main.dart`), shared core infrastructure (`core/`), and domain feature modules (`features/`).

## Interface
- `main()` / `TupiLingoApp`: Application bootstrap, Supabase/dotenv/security initialization, and root `MaterialApp` / `GoRouter` setup in `main.dart`.
- [core](./core/README.md) - Shared core infrastructure (networking, security, audio, telemetry, theme, widgets).
- [features](./features/README.md) - Domain feature modules.

## Invariants
- Core initialization (dotenv, Supabase, `CryptoEngine`, `SettingsService`) must complete before launching the widget tree.
- Feature modules depend on `core/`, not vice versa.

## Side Effects
- Initializes Supabase, `FlutterSecureStorage`, `SharedPreferences`, `AudioManager`, and `TelemetryService` at startup.

## Verification
- Run: `flutter test`
