# Curriculum Feature

## Overview
Models the pedagogical curriculum DAG (territories, chapters, lessons, concepts), learning objectives, prerequisite unlocking rules, and Riverpod territory curriculum state.

## Subdirectories & Boundaries
- `data`: [./data/README.md](./data/README.md) - In-memory `CurriculumRepositoryImpl` with seeded nodes and per-user completion sets.
- `domain`: [./domain/README.md](./domain/README.md) - Entities (`CurriculumNode`, `LearningObjective`), repository contract, and `PrerequisiteEngine`.
- `presentation`: [./presentation/README.md](./presentation/README.md) - Riverpod providers exposing sorted, unlock-evaluated territory curriculum nodes.
