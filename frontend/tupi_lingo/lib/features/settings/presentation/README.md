# Settings Presentation

## Overview
Provides the user settings UI for toggling audio/haptics/accessibility/learning preferences, replaying the onboarding tour, clearing cache, and configuring the backend/tunnel server URL.

## Interface
- `SettingsScreen`: `StatefulWidget` (`const SettingsScreen({super.key, this.onReplayTour})`).

## Invariants
- Subscribes to `SettingsService.instance` on `initState` and removes the listener in `dispose()`.
- Server override edits validate/persist configuration before closing the modal bottom sheet.

## Side Effects
- Reads/writes custom server URL in `SharedPreferences` and fetches Cloudflare tunnel config (`tunnel_url.json`) over HTTP from Supabase public storage.
- Calls `SettingsService` mutators/cache clearing, plays tap sounds via `AudioManager.instance.playTap()`, and opens modal bottom sheets or pushes screens.

## Verification
- Run: `flutter test`
