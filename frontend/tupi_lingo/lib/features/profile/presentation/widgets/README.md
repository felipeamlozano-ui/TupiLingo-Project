# Profile Presentation Widgets

## Overview
Visual dashboard widgets rendered inside the learner profile screen, including level gauge, XP bar, streak card, chapter performance chart, recent lessons, and achievements gallery.

## Interface
- `AchievementGallery`: `StatefulWidget` filtering and inspecting `unlockedAchievements` and `lockedAchievements` via detail modals.
- `NivelGauge`: `StatelessWidget` displaying level `1..10` (`tierTitle`, `tierDescription`) using custom arc painting (`_GaugePainter`).
- `PerformanceChart`: `StatelessWidget` visualizing `desempenho` per chapter.
- `RecentLessonsList`: `StatelessWidget` listing recent lesson history (`historico`).
- `StreakCard`: `StatelessWidget` rendering `streakDays`, `maiorStreak`, and `motivationalMessage`.
- `XpProgressBar`: `StatelessWidget` calculating and displaying level progress from `xpTotal`.

## Invariants
- `NivelGauge` clamps/maps levels `1..10` to deterministic tier titles and arc progress `[0.0, 1.0]`.
- `AchievementGallery` supports category filtering (`'Todas'`, etc.) without mutating input lists.

## Side Effects
- `AchievementGallery` opens modal dialogs/sheets to inspect individual achievements.

## Verification
- Run: `flutter test`
