# Onboarding Application

## Overview
Manages the multi-step onboarding flow state machine, user preferences draft, and embedded demo lesson progress.

## Interface
- `IntroController`: `ChangeNotifier` with `totalSteps = 9`.
  - Navigation: `goToStep(int step)`, `nextStep()`, `previousStep()`.
  - Draft mutations: `setMotivation(String)`, `setSource(String)`, `setTupiLevel(String)`, `setDailyGoal(int minutes)`, `setName(String)`.
  - Demo lesson: `startDemoLesson()`, `setDemoVerification({required bool isCorrect})`, `advanceDemoSubStep({required int totalSubSteps})`.

## Invariants
- Step index is clamped within `0..totalSteps - 1`.
- Mutating draft choices updates the in-memory `OnboardingDraft` and notifies listeners before persisting.

## Side Effects
- Persists `OnboardingDraft` updates via `OnboardingRepository`.
- Emits funnel events via `OnboardingAnalytics` (`logStepViewed`, `logMotivationSelected`, `logLevelSelected`, `logDailyGoalSelected`, `logDemoStarted`, `logDemoStepCompleted`, `logDemoFinished`).
- Notifies Flutter widget listeners via `notifyListeners()`.

## Verification
- Run: `flutter test`
