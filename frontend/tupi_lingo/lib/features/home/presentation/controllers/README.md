# Home Presentation Controllers

## Overview
Provides `HomeController`, a `ChangeNotifier` managing active tab state, player stats (XP, streak, conchas, active variant), trail chapter data, stale-while-revalidate caching, and next-lesson prefetching.

## Interface
- `HomeController` (`home_controller.dart`): Extends `ChangeNotifier`.
  - Getters: `isLoading`, `errorMessage`, `currentTabIndex`, `isAdmin`, `streakDays`, `conchas`, `xpTotal`, `varianteNome`, `varianteAtivaId`, `capitulos`, `rawCapitulos`, `totalLicoesCompletas`, `totalLicoes`.
  - Methods: `setTabIndex(int index)`, `updateConchasDelta(int delta)`, `setVarianteAtiva(int id, String nome)`, `loadUserDataAndTrail({bool forceRefresh = false})`, `updateFromPayload(Map<String, dynamic> data)`, `dispose()`.
  - Static helper: `HomeController.parseLicaoStatus(String raw)` -> `LicaoStatus`.

## Invariants
- Registers a listener on `AppProgressionNotifier.instance` at construction and removes it on `dispose`.
- Consumes `AppProgressionNotifier.instance.consumeLastConchasGained()` on progression updates for immediate UI feedback.
- Uses `ApiCacheManager.instance.getStaleWhileRevalidate` to hydrate trail data from cache before network revalidation.

## Side Effects
- Reads `Supabase.instance.client.auth.currentSession` and `dotenv.env['API_URL']`.
- Triggers encrypted cache reads/writes and HTTP trail/lesson prefetching via `ApiCacheManager.instance`.
- Notifies `ChangeNotifier` listeners on state updates.

## Verification
- Run: `flutter test`
