# Onboarding Domain

## Overview
Defines the onboarding user draft model and the static 90-second interactive Tupi demo lesson curriculum.

## Interface
- `OnboardingDraft`: Immutable state model (`motivation`, `source`, `tupiLevel`, `dailyGoalMinutes`, `demoCompleted`, `stepIndex`, `name`) with `copyWith`, `toMap`, `fromMap`, `toJson`, `fromJson`.
- `DemoStepType`: Enum (`vocabCard`, `multipleChoice`, `matching`, `fillInTheBlank`).
- `DemoStepItem`: Immutable demo exercise item (`type`, `title`, `subtitle`, `tupiWord`, `portugueseWord`, `pronunciation`, `explanation`, `options`, `correctOptionIndex`, `matchingPairs`, `sentenceWithBlank`, `correctBlankAnswer`, `wordBank`).
- `DemoLessonContent`: Static `List<DemoStepItem> steps` containing the curated onboarding demo exercises.

## Invariants
- `OnboardingDraft` serialization (`toJson` / `fromJson`) round-trips all onboarding fields cleanly.
- `DemoLessonContent.steps` is immutable (`const` list).

## Side Effects
- None (pure domain models and static curriculum data).

## Verification
- Run: `flutter test`
