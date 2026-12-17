# Onboarding Tour Presentation

## Overview
Implements the interactive coach-mark spotlight overlay and controller for guiding new users through the app interface.

## Interface
- `TourStepTarget`: Configuration object describing a highlighted widget `GlobalKey`, mascot mood, title, and speech message.
- `CoachMarkOverlay`: Static overlay manager (`CoachMarkOverlay.show(...)`, `CoachMarkOverlay.hide()`) painting a darkened spotlight cutout (`_SpotlightPainter`).
- `TourController`: Singleton (`TourController.instance`) orchestrating `maybeStartFullTour(...)`, `maybeStartPart1(...)`, and `maybeStartPart2(...)`.

## Invariants
- Only one `OverlayEntry` (`_currentEntry`) is active at a time; showing or finishing a tour removes any prior overlay cleanly.
- Tours only auto-start when `OnboardingRepository` reports the corresponding tour flag as incomplete.

## Side Effects
- Inserts and removes `OverlayEntry` widgets on the root `Overlay`.
- Plays tap sounds via `AudioManager.instance.playTap()`.
- Persists tour completion/skip state via `OnboardingRepository` and logs events via `OnboardingAnalytics`.

## Verification
- Run: `flutter test`
