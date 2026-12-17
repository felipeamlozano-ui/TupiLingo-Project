# Adaptive Leveling Domain

## Overview
Pure domain layer defining adaptive leveling entities, Ebbinghaus decay policies, repository contracts, and IRT/BKT mathematical services.

## Subdirectories & Boundaries
- `entities`: [./entities/README.md](./entities/README.md) - Immutable models (`CognitiveProfile`, `DifficultyTarget`, `KnowledgeState`, `KnowledgeStateType`).
- `policies`: [./policies/README.md](./policies/README.md) - Temporal decay evaluation and half-life update rules (`MasteryTransitionPolicy`).
- `repositories`: [./repositories/README.md](./repositories/README.md) - Abstract persistence contract (`AdaptiveLevelingRepository`).
- `services`: [./services/README.md](./services/README.md) - IRT 3PL difficulty planner (`DifficultyPlanner`) and BKT engine (`KnowledgeTracingEngine`).
