# Feature Flags Domain Repositories

## Overview
Defines the abstract repository contract for querying cached feature flags, evaluating user-scoped activation, syncing remote state, and managing local overrides.

## Interface
- `FeatureFlagRepository` (`feature_flag_repository.dart`):
  - `getCachedFlags()` -> `Map<String, FeatureFlag>`
  - `getFlag(String flagId)` -> `FeatureFlag`
  - `isEnabled(String flagId, {String? userId})` -> `bool`
  - `syncFlags()` -> `Future<Map<String, FeatureFlag>>`
  - `setFlagOverride(String flagId, bool isEnabled)` -> `Future<void>`
  - `clearOverrides()` -> `Future<void>`

## Invariants
- Abstracts local caching and remote Supabase flag synchronization from application providers.

## Side Effects
- None (abstract interface only).

## Verification
- Run: `flutter test`
