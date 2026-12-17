# Feature Flags Data Repositories

## Overview
Coordinates local cache/override reads and remote Supabase synchronization to implement `FeatureFlagRepository`.

## Interface
- `FeatureFlagRepositoryImpl` (`feature_flag_repository_impl.dart`): Implements `FeatureFlagRepository`.
  - `FeatureFlagRepositoryImpl({FlagLocalDataSource? localDataSource, FlagRemoteDataSource? remoteDataSource})`
  - `init()` -> `Future<void>`
  - `getCachedFlags()` -> `Map<String, FeatureFlag>`
  - `getFlag(String flagId)` -> `FeatureFlag`
  - `isEnabled(String flagId, {String? userId})` -> `bool`
  - `syncFlags()` -> `Future<Map<String, FeatureFlag>>`
  - `setFlagOverride(String flagId, bool isEnabled)` -> `Future<void>`
  - `clearOverrides()` -> `Future<void>`

## Invariants
- `isEnabled` delegates rollout evaluation to `FeatureFlag.isActiveFor(userId)`.
- `syncFlags` persists non-empty remote flag maps via `_localDataSource.saveFlags` and always returns `_localDataSource.getAllFlags()` (preserving local overrides).

## Side Effects
- Performs network reads against Supabase (`FlagRemoteDataSource.fetchFlags`) and disk persistence via `FlagLocalDataSource`.

## Verification
- Run: `flutter test`
