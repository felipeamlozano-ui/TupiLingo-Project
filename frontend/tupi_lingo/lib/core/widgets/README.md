# Core Widgets

## Overview
Reusable UI components, gamification badges, and cosmetic avatar rendering shared across TupiLingo screens.

## Interface
- `TupiButton` (`tupi_button.dart`): Styled primary action button with `text`, `onPressed`, `isLoading`, optional `icon`, `backgroundColor`, `foregroundColor`, `height`, `borderRadius`, and `elevation`.
- `TupiCard` (`tupi_card.dart`): Styled surface container with `child`, `padding`, `margin`, `onTap`, `backgroundColor`, `borderColor`, `borderRadius`, and `elevation`.
- `ConchasCounterBadge` (`conchas_counter_badge.dart`): Shell currency badge displaying `conchas` count with optional `onTap`.
- `StreakFlameBadge` (`streak_flame_badge.dart`): Daily streak badge displaying `streak` count with optional `onTap`.
- `AvatarCosmeticConfig` & `FrameCosmeticConfig` (`user_avatar_widget.dart`): Static `catalog` maps defining avatar gradients/icons and frame borders/shadows.
- `UserAvatarWidget` (`user_avatar_widget.dart`): Renders a user's avatar, equipped cosmetic avatar/frame from `StoreService` (or overrides), and optional edit badge (`showEditBadge`, `onTap`).

## Invariants
- `UserAvatarWidget` falls back gracefully to initials/default cosmetics when `overrideAvatarId` or `overrideFrameId` is absent or not in `catalog`.

## Side Effects
- `UserAvatarWidget` reads equipped cosmetics from `StoreService`; all other widgets are pure stateless UI components.

## Verification
- Run: `flutter analyze lib/core/widgets/`
