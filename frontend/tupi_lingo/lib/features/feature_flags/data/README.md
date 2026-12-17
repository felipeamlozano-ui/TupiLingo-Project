# Feature Flags Data

## Overview
Data layer combining `SharedPreferences` local caching/overrides with Supabase remote flag synchronization.

## Subdirectories & Boundaries
- `datasources`: [./datasources/README.md](./datasources/README.md) - `FlagLocalDataSource` (`SharedPreferences` + defaults) and `FlagRemoteDataSource` (Supabase `feature_flags` table).
- `repositories`: [./repositories/README.md](./repositories/README.md) - `FeatureFlagRepositoryImpl` coordinating cache, overrides, and remote sync.
