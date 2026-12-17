# Rewards Presentation Widgets

## Overview
Custom-painted Marajoara reward chest painters and interactive animated chest reveal widget.

## Interface
- `MarajoaraChestBasePainter`: `CustomPainter` rendering the decorated chest base.
- `MarajoaraChestLidPainter`: `CustomPainter` rendering the decorated chest lid.
- `ChestAnimState`: Enum representing chest animation states.
- `IndigenousArtifactChest`: `StatefulWidget` coordinating shake/open animations, particle bursts, and `IndigenousReward` reveal.

## Invariants
- `MarajoaraChestBasePainter` and `MarajoaraChestLidPainter` return `false` from `shouldRepaint` (static geometry).
- `IndigenousArtifactChest` disposes its animation controllers/tickers in `dispose()`.

## Side Effects
- Drives frame-by-frame animation tickers, updates `ParticleMemoryPool`, and invokes parent completion/reward callbacks.

## Verification
- Run: `flutter test`
