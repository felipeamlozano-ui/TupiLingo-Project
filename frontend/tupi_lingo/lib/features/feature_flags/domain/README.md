# Feature Flags Domain

## Overview
Pure domain layer defining feature flag models, deterministic percentage rollout evaluation, canonical flag identifiers, and the repository contract.

## Subdirectories & Boundaries
- `entities`: [./entities/README.md](./entities/README.md) - `FeatureFlag` entity and `FlagIds` constant registry.
- `repositories`: [./repositories/README.md](./repositories/README.md) - Abstract `FeatureFlagRepository` interface.
