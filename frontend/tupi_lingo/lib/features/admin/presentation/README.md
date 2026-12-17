# Admin Presentation

## Overview
Implements the curriculum administration console (`AdminScreen`) for managing chapters, lessons, and exercises, plus an entry point into the Platform Suite.

## Interface
- `AdminScreen` (`admin_screen.dart`): `StatefulWidget` loading admin trail data and hosting tabs for chapters, lessons, exercises, and launching `PlatformSuiteShell`.
- `CapitulosAdminTab` (`capitulos_admin.dart`): Stateless tab managing CRUD dialogs for chapters (`variantes`, `onRefresh`).
- `LicoesAdminTab` (`licoes_admin.dart`): Stateful tab managing CRUD dialogs for lessons per chapter (`variantes`, `onRefresh`).
- `ExerciciosAdminTab` (`exercicios_admin.dart`): Stateful tab managing CRUD dialogs and exercise-type validation for exercises per lesson (`variantes`, `onRefresh`).
- Subdirectories:
  - [./platform_suite/README.md](./platform_suite/README.md) - Unified shell for Developer Console and Security Console.

## Invariants
- `ExerciciosAdminTab` validates exercise inputs before submission: non-empty prompt, at least 2 options with `resposta_correta` clamped to `[0, opts.length - 1]`, `___` placeholder for fill-in-the-blank items, and matching column lengths (min 2) for matching exercises.

## Side Effects
- Performs `ApiClient` GET/POST/PUT/DELETE requests against `/api/v1/admin/trilha/dados/`, `/api/v1/admin/trilha/capitulos/`, `/api/v1/admin/trilha/licoes/`, and `/api/v1/admin/trilha/exercicios/`.
- Opens modal dialogs, displays `SnackBar` notifications, and navigates to `PlatformSuiteShell` via `Navigator.of(context).push(...)`.

## Verification
- Run: `flutter test`
