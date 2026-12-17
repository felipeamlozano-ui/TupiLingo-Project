# Core Audio

## Overview
Preloaded sound-effects singleton (`audio_manager.dart`) backed by `package:audioplayers` for immediate lesson feedback and tap audio.

## Interface
- `AudioManager`: Singleton (`AudioManager.instance`).
  - `Future<void> initialize()`: Preloads `audio/correct.wav`, `audio/incorrect.wav`, `audio/chest.wav`, and a 3-player pool for `audio/tap.wav`.
  - `Future<void> playCorrect()`: Plays feedback audio and triggers `HapticFeedback.lightImpact()`.
  - `Future<void> playIncorrect()`: Plays error audio and triggers `HapticFeedback.mediumImpact()`.
  - `Future<void> playTap()`: Round-robin plays from the `_tapPlayers` pool (`_tapPoolSize = 3`).
  - `Future<void> playChestReward()`: Plays reward audio and triggers `HapticFeedback.heavyImpact()`.
  - `void dispose()`: Disposes all `AudioPlayer` instances and resets initialization state.

## Invariants
- `initialize()` is idempotent once `_initialized == true`.
- Sound playback respects `SettingsService.instance.soundEnabled` and only plays when enabled.
- Tap playback cycles through a fixed pool of 3 `AudioPlayer` instances to prevent overlapping clip cutoff.

## Side Effects
- Loads bundled asset audio into native/web `AudioPlayer` instances.
- Triggers platform haptic feedback (`HapticFeedback`) on `playCorrect`, `playIncorrect`, and `playChestReward`.

## Verification
- Run: `flutter analyze lib/core/audio/audio_manager.dart`
