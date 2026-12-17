# Auth Registration Steps

## Overview
Contains the individual stateless step widgets for the multi-step onboarding and registration wizard.

## Interface
- `StepNameWidget` (`step_name_widget.dart`): Captures the user's name via `nameController` with `onContinue` and `continueButton`.
- `StepSourceWidget` (`step_source_widget.dart`): Displays acquisition source choices (`sourceOptions`, `selectedSource`, `onSelectSource`, `continueButton`).
- `StepLevelWidget` (`step_level_widget.dart`): Displays initial proficiency options (`levelOptions`, `selectedLevel`, `onSelectLevel`, `actionButton`).
- `StepCredentialsWidget` (`step_credentials_widget.dart`): Captures email and password (`emailController`, `passwordController`, `obscurePassword`, `onTogglePasswordVisibility`, `onSubmit`, `isLoading`) and links to legal/terms pages.

## Invariants
- Step widgets are stateless and delegate all state mutations, validation, and submission logic to parent callbacks.

## Side Effects
- `StepCredentialsWidget` pushes a legal/terms route via `Navigator.of(context).push(...)` when the user taps the terms link.

## Verification
- Run: `flutter test`
