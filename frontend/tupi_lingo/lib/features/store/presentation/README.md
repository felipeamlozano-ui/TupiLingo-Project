# Store Presentation

## Overview
Displays the cultural cosmetics store where learners browse themes, avatars, and frames, spend Conchas currency, and equip unlocked items.

## Interface
- `StoreScreen`: `StatefulWidget` (`const StoreScreen({super.key, this.initialConchas})`).

## Invariants
- Pops back with the updated Conchas balance (`Navigator.of(context).pop(_conchas)`) so caller screens stay synchronized.
- Requires explicit confirmation dialog before completing a cosmetic purchase.

## Side Effects
- Calls `StoreService.instance` (`fetchCatalog`, `purchaseCosmetic`, `equipCosmetic`).
- Plays tap feedback via `AudioManager.instance.playTap()` and opens confirmation/info `showDialog` modals.

## Verification
- Run: `flutter test`
