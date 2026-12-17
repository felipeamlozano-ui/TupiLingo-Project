# Home Data Models

## Overview
Defines the typed map models for chapters, lessons, and milestone chests along with static cultural guide catalogs per chapter.

## Interface
- `ChapterVocabItem` (`chapter_cultural_guides.dart`): Vocabulary entry (`tupi`, `portugues`, optional `transliteracao`, optional `exemplo`).
- `ChapterCulturalGuide` (`chapter_cultural_guides.dart`): Cultural guide metadata (`numero`, `titulo`, `subtitulo`, `icone`, `saberesAncestrais`, `curiosidadeLinguistica`, `expressaoDestaque`, `expressaoTraducao`, `vocabulario`) with `ChapterCulturalGuide.getForChapter(int numero, {String? defaultTitulo})`.
- `LicaoStatus` (`trail_map_models.dart`): Enum `{ bloqueada, disponivel, emAndamento, concluida }`.
- `LicaoMapData` (`trail_map_models.dart`): Lesson node data (`id`, `titulo`, `descricao`, `numero`, `xpBase`, `posX`, `posY`, `status`, `earnedXp`, `isDynamicAi`, `aiPromptTheme`, `copyWith(...)`).
- `ChestRewardMapData` (`trail_map_models.dart`): Milestone chest data (`milestoneIndex`, `status`, `unlocked`, `collected`, `recompensaXp`, `recompensaConchas`, `afterLessonNumber`).
- `CapituloMapData` (`trail_map_models.dart`): Chapter data (`id`, `titulo`, `descricao`, `numero`, `paletteColor`, `licoes`, `chestReward`, `moduleProgressPercentage`, `copyWith(...)`).

## Invariants
- `ChapterCulturalGuide.getForChapter` always returns a guide (falling back to a default guide using `defaultTitulo` if the chapter number is not in the static catalog).

## Side Effects
- None. Static data structures and immutable models.

## Verification
- Run: `flutter test`
