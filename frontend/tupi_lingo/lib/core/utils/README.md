# Core Utils

## Overview
Pure utility helpers (`stable_shuffle.dart`) providing deterministic/deranged permutations where no element stays in its original position.

## Interface
- `StableShuffle`:
  - `static List<T> derangedShuffle<T>(List<T> list, {math.Random? random})`: Returns a shuffled copy of `list` with no fixed points (`result[i] != original[i]` when `list.length > 1`).
  - `static List<int> derangedIndices(int length, {math.Random? random})`: Returns a deranged permutation of indices `0..length-1`.

## Invariants
- Does not mutate the input `list`.
- For `length <= 1`, returns a copy without swapping; for `length >= 2`, guarantees every index moves from its original position (useful for matching exercises).

## Side Effects
- None (pure functions; uses provided `math.Random` or default `math.Random()`).

## Verification
- Run: `flutter analyze lib/core/utils/stable_shuffle.dart`
