# Dashboard Feature

## Overview
Learner progress analytics dashboard presenting XP history, streaks, lesson completion, accuracy, radar skill dimensions, and vocabulary category mastery.

## Subdirectories & Boundaries
- `data`: [./data/README.md](./data/README.md) - `UserProgressStatsModel` JSON mapper and `DashboardRepositoryImpl` with 30s TTL cache.
- `domain`: [./domain/README.md](./domain/README.md) - Progress stats domain entities and `DashboardRepository` contract.
- `presentation`: [./presentation/README.md](./presentation/README.md) - `ProgressDashboardScreen` and custom radar, bar, and vocabulary mastery widgets.
