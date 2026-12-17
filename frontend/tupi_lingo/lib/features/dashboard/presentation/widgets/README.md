# Dashboard Presentation Widgets

## Overview
Provides data-visualization widgets for the progress dashboard: a custom-painted mastery radar chart, an interactive 3D-styled weekly XP bar chart, and a vocabulary mastery breakdown card.

## Interface
- `MasteryDimension` (`mastery_radar_chart.dart`): Axis descriptor (`label`, `score` in `0.0..1.0`).
- `MasteryRadarChart` (`mastery_radar_chart.dart`): Stateless radar chart rendering `List<MasteryDimension>` via `_RadarChartPainter`.
- `Progress3DBarChart` (`progress_3d_bar_chart.dart`): Stateful bar chart visualizing `List<DailyXpData>` with touch-index highlighting.
- `VocabularyMasteryCard` (`vocabulary_mastery_card.dart`): Stateless breakdown card displaying `List<CategoryMastery>` and `totalWords`.

## Invariants
- `_RadarChartPainter` clamps rendered dimension scores to `[0.05, 1.0]` so polygons remain visible even at zero score.
- `Progress3DBarChart` clamps axis grid intervals to `[20, 100]` relative to `maxVal / 3`.

## Side Effects
- None directly; `Progress3DBarChart` updates local `_touchedGroupIndex` widget state on pointer/touch interaction.

## Verification
- Run: `flutter test`
