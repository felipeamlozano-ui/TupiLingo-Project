# Profile Presentation

## Overview
Implements the learner profile screen showing user progression, level-up celebrations, achievements, cosmetic store access, and legal/session actions.

## Interface
- `ProfileScreen`: `StatefulWidget` (`const ProfileScreen({super.key})`).
- Subdirectories:
  - [./widgets/README.md](./widgets/README.md) - Profile visualization and achievement gallery widgets.

## Invariants
- Listens to `AppProgressionNotifier.instance` and refreshes profile data automatically when progression changes, detaching its listener in `dispose()`.
- Tracks `_previousLevelInMemory` to trigger level-up celebrations only when the learner advances to a higher level.

## Side Effects
- Calls `GET $baseUrl/api/v1/auth/profile` via `ApiClient` and refreshes or signs out of `Supabase.instance.client.auth` on session expiry/logout.
- Navigates to `StoreScreen` and `TermsOfUseScreen`, and shows level-up celebration dialogs.

## Verification
- Run: `flutter test`
