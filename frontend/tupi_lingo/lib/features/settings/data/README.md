# Settings Data

## Overview
Persists and broadcasts user preferences for audio, haptics, reminders, content updates, reduced motion, instant translation, and phonetic guides.

## Interface
- `SettingsService`: `ChangeNotifier` singleton (`SettingsService.instance`).
  - Initialization & cache: `Future<void> initialize()`, `Future<void> clearAppCache()`.
  - Getters: `soundEffects`, `hapticFeedback`, `dailyReminder`, `contentUpdates`, `reducedMotion`, `instantTranslation`, `phoneticGuide`.
  - Setters: `setSoundEffects`, `setHapticFeedback`, `setDailyReminder`, `setContentUpdates`, `setReducedMotion`, `setInstantTranslation`, `setPhoneticGuide`.

## Invariants
- `initialize()` is idempotent (`_initialized` guard) and hydrates defaults before notifying listeners.
- Every setter persists to `SharedPreferences` (`settings_*` keys) and notifies listeners.

## Side Effects
- Reads, writes, and clears preference/cache keys in `SharedPreferences`.
- Triggers `ChangeNotifier.notifyListeners()` on state changes.

## Verification
- Run: `flutter test`
