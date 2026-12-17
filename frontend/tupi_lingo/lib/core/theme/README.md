# Core Theme

## Overview
Application theming, semantic color tokens, and reactive light/dark mode management (`app_theme.dart`, `app_colors.dart`).

## Interface
- `ThemeNotifier` (`app_theme.dart`): `ValueNotifier<ThemeMode>` managing persisted and user-synced theme preferences.
- `AppTheme` (`app_theme.dart`):
  - `lightTheme`, `darkTheme`: Configured `ThemeData` instances.
  - Semantic tokens: `xpColor`, `xpColorDark`, `streakColor`, `shellColor`, plus light/dark palette getters.
  - Context-aware helpers: `isDark(context)`, `bg(context)`, `surface(context)`, `surfaceSubtle(context)`, `border(context)`, `textPrimary(context)`, `textSecondary(context)`, `primary(context)`, `primaryDark(context)`, `accent(context)`, `accentDark(context)`, `nodeLocked(context)`, `nodeLockedBorder(context)`.
- `AppColors` (`app_colors.dart`): Static color constants (`background`, `subtitle`, `primary`, `accent`, `cardSurface`, `inputBorder`, `secondaryText`, `titleColor`) and `dynamic*` helpers delegating to `AppTheme`.

## Invariants
- `AppTheme` context helpers automatically switch between light and dark color tokens based on `Theme.of(context).brightness`.

## Side Effects
- `ThemeNotifier` reads and persists theme mode in `SharedPreferences` / `SecureVault` and syncs theme preferences with `Supabase` when authenticated.

## Verification
- Run: `flutter analyze lib/core/theme/`
