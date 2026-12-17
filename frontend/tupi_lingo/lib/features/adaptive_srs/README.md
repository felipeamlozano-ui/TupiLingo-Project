# Adaptive SRS Feature

## Overview
Adaptive Spaced-Repetition System (SRS) that detects decaying knowledge nodes via Ebbinghaus retrievability and organizes them into thematic contextual review sessions.

## Subdirectories & Boundaries
- `data`: [./data/README.md](./data/README.md) - In-memory repository for pending and completed review sessions.
- `domain`: [./domain/README.md](./domain/README.md) - `ContextualReviewSession` entity, repository contract, and `AdaptiveReviewScheduler`.
- `presentation`: [./presentation/README.md](./presentation/README.md) - Riverpod providers exposing the scheduler, repository, and pending reviews.
