# Adaptive Leveling Feature

## Overview
Adaptive proficiency engine combining Item Response Theory (IRT 3PL), Bayesian Knowledge Tracing (BKT), and Ebbinghaus memory-decay policies to personalize learner difficulty and mastery progression per linguistic variant.

## Subdirectories & Boundaries
- `data`: [./data/README.md](./data/README.md) - In-memory repository implementations for cognitive profiles and knowledge states.
- `domain`: [./domain/README.md](./domain/README.md) - Core entities, Ebbinghaus decay policies, repository contracts, and IRT/BKT services.
- `presentation`: [./presentation/README.md](./presentation/README.md) - Riverpod providers and `CognitiveProfileNotifier` state orchestration.
