# Core Algorithms

## Overview
Generic 2D spatial indexing structures (`quad_tree.dart`) supporting fast point-in-rect queries over UI or map coordinates.

## Interface
- `SpatialItem<T>`: Immutable container holding `Rect bounds` and `T data`.
- `SpatialQuadTree<T>`: Recursive 2D quad-tree parameterized by `Rect boundary`, `int capacity` (default `4`), `int maxDepth` (default `6`), and `int depth` (default `0`).
  - `bool insert(SpatialItem<T> item)`: Inserts an item intersecting `boundary` (subdividing when capacity is exceeded and `depth < maxDepth`).
  - `List<T> queryPoint(Offset point)`: Returns all `data` entries whose `bounds` contain `point`.
  - `void clear()`: Clears stored items and child quadrants recursively.

## Invariants
- Items whose `bounds` do not overlap `boundary` are rejected (`insert` returns `false`).
- Subdivision stops once `depth >= maxDepth`; overflowing items remain in the leaf node.
- An item spanning multiple quadrants may be stored in multiple child quadrants.

## Side Effects
- Pure in-memory data structure; mutates internal node lists and child quadrants (`_items`, `_divided`, quadrants) on `insert` and `clear`.

## Verification
- Run: `flutter analyze lib/core/algorithms/quad_tree.dart`
