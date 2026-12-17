# Adaptive SRS Domain

## Overview
Pure domain layer for adaptive spaced-repetition scheduling, modeling contextual review sessions, repository contracts, and Ebbinghaus retrievability planning.

## Subdirectories & Boundaries
- `entities`: [./entities/README.md](./entities/README.md) - Immutable `ContextualReviewSession` entity.
- `repositories`: [./repositories/README.md](./repositories/README.md) - Abstract `AdaptiveSRSRepository` persistence contract.
- `services`: [./services/README.md](./services/README.md) - `AdaptiveReviewScheduler` for due-item detection and thematic review session clustering.
