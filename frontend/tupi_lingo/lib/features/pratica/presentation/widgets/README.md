# Pratica Presentation Widgets

## Overview
UI components for rendering thematic practice questions, immediate feedback sheets, and end-of-session summaries.

## Interface
- `ThematicFeedbackSheet`: `StatelessWidget` with static `show(...)` helper opening a modal bottom sheet for answer feedback.
- `ThematicMultipleChoiceView`: `StatelessWidget` for multiple-choice thematic questions.
- `ThematicFillBlankView`: `StatelessWidget` for fill-in-the-blank thematic questions.
- `ThematicFreeTextView`: `StatelessWidget` for free-text answer input.
- `ThematicMatchingView`: `StatefulWidget` for column-matching thematic questions.
- `ThematicSummaryView`: `StatelessWidget` displaying session accuracy, XP/rewards, and completion action.

## Invariants
- `ThematicMatchingView` maintains stable shuffled column mappings across widget updates (`didUpdateWidget`).
- `ThematicFeedbackSheet.show` blocks unintended dismissal when required by the practice flow and pops cleanly on continue.

## Side Effects
- Displays modal bottom sheets (`showModalBottomSheet`) and triggers parent callbacks for answer updates and session completion.

## Verification
- Run: `flutter test`
