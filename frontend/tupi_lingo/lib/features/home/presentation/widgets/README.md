# Home Presentation Widgets

## Overview
Houses the modular UI widgets for the Home screen: trail canvas, app bar, bottom navigation bar, chapter banner, cultural guide, flashcards, lesson modal, language switcher, and initial level selector.

## Interface
- `ChapterBannerCard` (`chapter_banner_card.dart`): Displays chapter title, friendly description, clamped progress bar (`moduleProgressPercentage / 100`), and `onCulturalGuideTap`.
- `CulturalGuideDialog` (`cultural_guide_dialog.dart`): Tabbed dialog (`CulturalGuideDialog.show(context, cap)`) presenting chapter vocabulary and cultural/historical notes.
- `FlashcardPracticeDialog` (`flashcard_practice_dialog.dart`): Stateful flashcard review dialog over `List<Map<String, String>> vocabulary`.
- `HomeBottomBar` (`home_bottom_bar.dart`): Bottom navigation bar supporting optional Admin tab (`isAdmin`) and tour `GlobalKey`s.
- `LanguageSwitcherBottomSheet` (`language_switcher_bottom_sheet.dart`): Variant selector sheet with `static List<Map<String, dynamic>>? cachedVariantes` and `static Future<void> preloadVariantes()`.
- `LessonStartModal` (`lesson_start_modal.dart`): Confirmation bottom sheet/modal for launching a `LicaoMapData` lesson.
- `SelectLevelScreen` (`select_level_screen.dart`): Stateful initial proficiency selection screen for a chosen `variante` map.
- `TrailAppBar` (`trail_app_bar.dart`): Top status bar displaying active variant, streak, conchas, XP, theme toggle, and tour `GlobalKey`s.
- `TrailCanvasView` (`trail_canvas_view.dart`): Renders the winding 3D lesson node path and milestone chest nodes for a `CapituloMapData`.

## Invariants
- `ChapterBannerCard` clamps progress values to `[0.0, 1.0]`.
- `LanguageSwitcherBottomSheet` caches fetched linguistic variants statically in `cachedVariantes` and invalidates `DashboardRepositoryImpl` when the active variant changes.
- `SelectLevelScreen` requires an authenticated `Supabase.instance.client.auth.currentSession` before posting the initial level.

## Side Effects
- `LanguageSwitcherBottomSheet` performs HTTP requests to load/update active variants, invalidates `DashboardRepositoryImpl`, and displays `SnackBar`s.
- `SelectLevelScreen` posts to the backend initial-level endpoint (`dotenv.env['API_URL']`), navigates to `/home` or `TesteScreen`, and shows `SnackBar`s.
- Dialogs and sheets push/pop `Navigator` routes.

## Verification
- Run: `flutter test`
