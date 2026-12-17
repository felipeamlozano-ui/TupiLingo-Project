# Assessment Presentation

## Overview
Implements the interactive placement assessment screen (`TesteScreen`) where learners pick a Tupi linguistic variant, either start at Level 1 or complete a dynamic placement quiz, and receive an evaluated starting proficiency level.

## Interface
- `TesteScreen` (`teste.dart`): `StatefulWidget` accepting `required String nivel` and optional `Map<String, dynamic>? initialVariante`.

## Invariants
- Synchronizes active linguistic variant with the backend before generating placement questions (`/api/v1/nivelamento/gerar-questao/`).
- Guards back-navigation during an active quiz via confirmation dialog (`_handleBackAttempt`).
- Invalidates dashboard and trail API caches and notifies `AppProgressionNotifier` whenever initial level or test evaluation completes.

## Side Effects
- Performs HTTP requests via `ApiClient` to `/api/v1/trilha/variantes/`, `/api/v1/nivelamento/definir-nivel-inicial/`, `/api/v1/auth/update-variante`, `/api/v1/nivelamento/gerar-questao/`, and `/api/v1/nivelamento/avaliar/`, falling back to `AppConfig.discoverWorkingBackendUrl()` on health/connection failure.
- Clears `ApiCacheManager.instance`, invalidates `DashboardRepositoryImpl`, triggers `AppProgressionNotifier.instance.notifyProgressionChanged()`, opens dialogs/bottom sheets, shows `SnackBar`s, and navigates to `/home`.

## Verification
- Run: `flutter test`
