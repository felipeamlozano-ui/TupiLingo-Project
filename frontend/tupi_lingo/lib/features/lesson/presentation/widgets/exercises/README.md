# Lesson Exercises Widgets

## Overview
Reusable interactive exercise views rendered inside the lesson player for multiple-choice, fill-in-the-blank, and column-matching activities.

## Interface
- `MultipleChoiceView`: `StatelessWidget` displaying selectable answer options (`options`, `selectedIndex`, `onSelect`).
- `FillInTheBlankView`: `StatefulWidget` displaying gapped Tupi text (`textoComLacunas`), word-tap translation tooltips (`wordTranslations`, fallback dictionary), and a `TextEditingController` input (`onChanged`).
- `MatchingColumnsView`: `StatefulWidget` pairing `leftItems` and shuffled `rightItems` using `initialAssociations` and `onAssociationsChanged`.

## Invariants
- `MatchingColumnsView` preserves stable right-column shuffling across rebuilds until items change (`didUpdateWidget`).
- `FillInTheBlankView` cleans punctuation tokens when resolving word-level translations and phonetic hints.

## Side Effects
- Invokes parent callbacks (`onSelect`, `onChanged`, `onAssociationsChanged`) and updates local selection/tooltip widget state.

## Verification
- Run: `flutter test`
