# Feature Flags Data Sources

## Overview
Implements local `SharedPreferences` persistence (with in-memory defaults and local overrides) and remote Supabase table fetching for feature flags.

## Interface
- `FlagLocalDataSource` (`flag_local_datasource.dart`):
  - `init()` -> `Future<void>`
  - `getAllFlags()` -> `Map<String, FeatureFlag>`
  - `getFlag(String flagId)` -> `FeatureFlag`
  - `saveFlags(Map<String, FeatureFlag> flags)` -> `Future<void>`
  - `setOverride(String flagId, bool isEnabled)` -> `Future<void>`
  - `clearOverrides()` -> `Future<void>`
- `FlagRemoteDataSource` (`flag_remote_datasource.dart`):
  - `FlagRemoteDataSource([SupabaseClient? _supabase])`
  - `fetchFlags()` -> `Future<Map<String, FeatureFlag>>`

## Invariants
- `FlagLocalDataSource` seeds defaults for all `FlagIds.allFlags` on construction and applies local overrides on top of remote/cached flags in `getAllFlags()` and `getFlag()`.
- `FlagLocalDataSource.getFlag` returns a disabled `FeatureFlag` fallback if `flagId` is unknown.

## Side Effects
- `FlagLocalDataSource` reads and writes JSON strings to `SharedPreferences` keys `'tupilingo_feature_flags_v1'` and `'tupilingo_flag_overrides_v1'`.
- `FlagRemoteDataSource.fetchFlags` queries Supabase table `feature_flags` via `Supabase.instance.client` (or injected `SupabaseClient`).

## Verification
- Run: `flutter test`
