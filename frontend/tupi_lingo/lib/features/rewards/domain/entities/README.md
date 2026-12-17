# Rewards Domain Entities

## Overview
Defines collectible indigenous cultural artifact rewards and their rarity tiers.

## Interface
- `RewardRarity`: Enum (`comum`, `raro`, `sagrado`, `mitico`).
- `IndigenousReward`: Immutable entity (`id`, `name`, `tupiName`, `meaning`, `culturalDescription`, `rarity`, `xpBonus`, `conchasBonus`, `assetIcon`) with factories `sampleMuiraquita()` and `sampleAcangatar()`.

## Invariants
- `IndigenousReward` instances are immutable (`const` constructor) with explicit rarity and XP/conchas bonus values.

## Side Effects
- None (pure domain entity definitions).

## Verification
- Run: `flutter test`
