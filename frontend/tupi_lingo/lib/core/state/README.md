# Core State

## Overview
Global progression change notification bus (`app_progression_notifier.dart`) used to coordinate UI refreshes and reward deltas across features without tight coupling.

## Interface
- `AppProgressionNotifier`: `ChangeNotifier` singleton (`AppProgressionNotifier.instance`).
  - `void notifyProgressUpdated({...})`: Records a progression update (including gained conchas) and notifies listeners.
  - `void notifyProgressionChanged()`: Broadcasts a generic progression change to listeners.
  - `int consumeLastConchasGained()`: Returns and resets the pending conchas delta.
  - `void markUpdatesConsumed()`: Clears pending update flags.

## Invariants
- `consumeLastConchasGained()` is destructive-read (returns the accumulated/last conchas delta once and resets it so rewards are not double-animated).

## Side Effects
- Notifies registered `ChangeNotifier` listeners in the widget tree.

## Verification
- Run: `flutter analyze lib/core/state/app_progression_notifier.dart`
