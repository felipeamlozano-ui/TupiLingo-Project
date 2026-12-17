# Home Presentation

## Overview
Hosts the primary `HomeScreen` shell coordinating the learning trail, thematic/flashcard practice, profile, settings, and admin tabs across mobile and desktop layouts.

## Interface
- `HomeScreen` (`home.dart`): `StatefulWidget` managing tab navigation, idle/debounce timers, lifecycle ticker pausing, Frame-0 cache hydration, optimistic lesson unlocking, chest collection, and tour anchor keys.
- Subdirectories:
  - [./controllers/README.md](./controllers/README.md) - `HomeController` `ChangeNotifier` with stale-while-revalidate trail loading and next-lesson prefetching.
  - [./tabs/README.md](./tabs/README.md) - `TrailTabView` and `PracticeTabView` tab bodies.
  - [./widgets/README.md](./widgets/README.md) - Trail canvas, app bar, bottom bar, chapter banner, cultural guide, flashcards, lesson modal, language switcher, and level selector.

## Invariants
- Hydrates trail map at Frame 0 from `ApiCacheManager.instance` before network roundtrips and prevents visual rollbacks via `_mergeCapitulosWithLocalProgress`.
- Pauses animation tickers when app lifecycle leaves `resumed` or after the 8-second idle timer expires.
- Cancels `_idleTimer` and `_progressionDebounceTimer`, and unregisters `AppProgressionNotifier.instance` and `WidgetsBindingObserver` on `dispose`.

## Side Effects
- Executes API calls via `ApiClient` and `http` against `/api/v1/trilha/$_varianteId/capitulos/`, `/api/v1/auth/check-user`, `/api/v1/admin/me`, and `/api/v1/trilha/capitulo/.../coletar/`.
- Reads/writes/invalidates `ApiCacheManager.instance`, invalidates `DashboardRepositoryImpl`, notifies `AppProgressionNotifier.instance`, plays/manages audio, opens dialogs/bottom sheets, shows `SnackBar`s, and pushes feature screens (`LessonPlayer`, `ProfileScreen`, `AdminScreen`, `StoreScreen`, `ThematicPracticeScreen`, `ProgressDashboardScreen`, `SettingsScreen`).

## Verification
- Run: `flutter test`
