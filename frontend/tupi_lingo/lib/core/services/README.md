# Core Services

## Overview
Device-level initialization helper (`device_permissions_and_locale_service.dart`) that requests runtime OS permissions and resolves the initial application locale.

## Interface
- `DevicePermissionsAndLocaleService`: Singleton (`DevicePermissionsAndLocaleService.instance`).
  - `Future<void> requestPermissionsAndResolveLocale()`: Requests OS permissions on non-web platforms and resolves the active locale.
  - `void refreshLocale()`: Re-evaluates and updates the resolved locale.

## Invariants
- Native permission requests are skipped when `kIsWeb == true`.

## Side Effects
- Prompts OS permission dialogs on mobile platforms and updates locale state.

## Verification
- Run: `flutter analyze lib/core/services/device_permissions_and_locale_service.dart`
