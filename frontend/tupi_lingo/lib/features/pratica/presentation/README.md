# Pratica Presentation

## Overview
Hosts the thematic practice screen that runs focused vocabulary and grammar sessions by theme and language variant, syncing answers via the offline outbox.

## Interface
- `ThematicPracticeScreen`: `StatefulWidget` configured with `tema`, optional `temaId`, `varianteId`, `varianteNome`, optional `initialConchas`, and `bypassCache`.
- Subdirectories:
  - [./widgets/README.md](./widgets/README.md) - Question views, feedback sheet, and summary view widgets.

## Invariants
- Every user interaction is enqueued into `ThematicOutboxService` before/during batch sync so progress is preserved across connectivity drops.
- Updates `AppProgressionNotifier` on session completion and returns `true` on `Navigator.pop(context, true)`.

## Side Effects
- Fetches thematic exercises and submits batches via `ApiClient` and `ThematicOutboxService`.
- Mutates `AppProgressionNotifier` progression state and displays `ThematicFeedbackSheet` modals.

## Verification
- Run: `flutter test`
