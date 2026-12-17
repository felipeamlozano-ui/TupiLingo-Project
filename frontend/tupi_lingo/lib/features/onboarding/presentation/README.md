# Onboarding Presentation

## Overview
Implements the multi-step onboarding flow screen, embedded 90-second interactive Tupi demo lesson, and guided product tour overlays.

## Interface
- `IntroFlowScreen`: `StatefulWidget` driving the 9-step onboarding questionnaire, preparation transition (`_PreparingStepWidget`), and interactive demo (`_DemoLessonItemView`).
- Subdirectories:
  - [./tour/README.md](./tour/README.md) - `TourController`, `TourStepTarget`, and `CoachMarkOverlay`.
  - [./widgets/README.md](./widgets/README.md) - `MascotAvatar`, `OnboardingProgressBar`, `SpeechBubble`, and `Tupi3DButton`.

## Invariants
- Connects to `IntroController` and disposes local controllers/timers on widget disposal.
- Demo exercise items play audio feedback matching verification correctness (`playCorrect` / `playIncorrect`).

## Side Effects
- Navigates via `Navigator.push` / `Navigator.pushReplacement` upon onboarding completion or signup/login transition.
- Plays audio feedback via `AudioManager.instance`.

## Verification
- Run: `flutter test`
