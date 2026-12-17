# Feature Flags Feature

## Overview
Provides deterministic, offline-first feature flag evaluation with `SharedPreferences` caching, local overrides, and Supabase remote synchronization.

## Subdirectories & Boundaries
- `application`: [./application/README.md](./application/README.md) - Riverpod providers and `FeatureFlagNotifier` state management.
- `data`: [./data/README.md](./data/README.md) - Local `SharedPreferences` and remote Supabase datasources plus `FeatureFlagRepositoryImpl`.
- `domain`: [./domain/README.md](./domain/README.md) - `FeatureFlag` rollout logic, `FlagIds` registry, and `FeatureFlagRepository` contract.
