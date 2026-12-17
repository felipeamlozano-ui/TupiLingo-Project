# Auth Registration Widgets

## Overview
Provides reusable styled container, selection card, and form input widgets used across the registration wizard steps.

## Interface
- `StepContainer` (`register_cards.dart`): Responsive layout wrapper around step `child` content.
- `SelectableSourceCard` (`register_cards.dart`): Selectable card with `icon`, `label`, `isSelected`, `onTap`, and `primaryColor` (default `0xFFD08A45`).
- `LevelOptionCard` (`register_cards.dart`): Selectable proficiency card with `icon`, `label`, `description`, `accentColor`, `isSelected`, and `onTap`.
- `RegisterTextField` (`register_text_field.dart`): Styled `TextField` wrapper accepting `controller`, `label`, `hint`, `icon`, `keyboardType`, `textInputAction`, `obscureText`, `suffixIcon`, `onSubmitted`, and `primaryColor`.

## Invariants
- All widgets are stateless presentation components controlled via constructor properties and callbacks.

## Side Effects
- None directly; invokes caller-supplied `onTap` and `onSubmitted` callbacks.

## Verification
- Run: `flutter test`
