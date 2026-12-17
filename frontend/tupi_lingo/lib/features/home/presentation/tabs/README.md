# Home Presentation Tabs

## Overview
Contains the top-level tab body views rendered inside `HomeScreen`: the learning trail tab and the thematic/flashcard practice tab.

## Interface
- `PracticeThemeItem` (`practice_tab_view.dart`): Descriptor for a practice theme (`id`, `titulo`, `icone`, `desc`, `xp`, `conchas`).
- `PracticeTabView` (`practice_tab_view.dart`): Stateless tab view displaying `predefinedThemes`, flashcard launcher (`onStartFlashcardSession`), thematic practice triggers (`onOpenThematicPractice`), custom AI theme launcher (`onShowCustomThemeDialog`), and chapter-filtered `vocabularyBank` (`vocabCategoryFilter`, `onVocabCategoryChanged`).
- `TrailTabView` (`trail_tab_view.dart`): Stateless tab view rendering chapter selector tabs (`capitulos`, `selectedCapituloIndex`, `onSelectCapituloIndex`) above `TrailCanvasView` with lesson/chest/cultural-guide callbacks and tour `GlobalKey`s.

## Invariants
- Both tab views are stateless and forward all user interactions via required callbacks.
- `TrailTabView` coordinates chapter switching with `selectedCapituloIndex` and attaches optional showcase `GlobalKey`s (`targetNodeKey`, `chapterBannerKey`).

## Side Effects
- None directly; invokes parent callbacks that trigger navigation, dialogs, or API calls.

## Verification
- Run: `flutter test`
