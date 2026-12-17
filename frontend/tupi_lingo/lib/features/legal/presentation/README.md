# Legal Presentation

## Overview
Provides the interactive Terms of Use, Privacy Policy, and linguistic/AI disclaimer acceptance screen.

## Interface
- `TermsOfUseScreen`: `StatefulWidget` presenting legal clauses, privacy summary, and interactive acceptance checkboxes.
  - `const TermsOfUseScreen({super.key, ...})`

## Invariants
- Acceptance confirmation cannot complete until the user checks the required consent boxes inside the modal flow.
- Returns `true` via `Navigator.of(context).pop(true)` only upon explicit user acceptance.

## Side Effects
- Manages `ScrollController` and `Timer`/animation state in `_TermsOfUseScreenState` and pops the active route on confirmation.

## Verification
- Run: `flutter test`
