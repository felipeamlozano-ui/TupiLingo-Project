# Feature Flags Application Providers

## Overview
Provides Riverpod providers and an `AsyncNotifier` managing cached feature flags, remote refresh, local overrides, and convenience boolean selectors.

## Interface
- `featureFlagRepositoryProvider` (`feature_flag_provider.dart`): `Provider<FeatureFlagRepository>` backed by `FeatureFlagRepositoryImpl`.
- `FeatureFlagNotifier` (`feature_flag_provider.dart`): `AsyncNotifier<Map<String, FeatureFlag>>` exposing `build()`, `refresh()`, `setOverride(String flagId, bool isEnabled)`, and `clearOverrides()`.
- `featureFlagNotifierProvider` (`feature_flag_provider.dart`): `AsyncNotifierProvider<FeatureFlagNotifier, Map<String, FeatureFlag>>`.
- `isFlagEnabledProvider` (`feature_flag_provider.dart`): `Provider.family<bool, String>`.
- Convenience boolean providers: `isMorphologyEngineEnabledProvider`, `isSemanticSearchEnabledProvider`, `isTruthLayerEnabledProvider`, `isSceneGraphEnabledProvider`, `isWorldStreamingEnabledProvider`, `isCustomThemesEnabledProvider`.

## Invariants
- `FeatureFlagNotifier.build()` returns locally cached flags immediately and attempts background `syncFlags()` without failing initialization if offline.
- `setOverride` and `clearOverrides` immediately update `state` from `repo.getCachedFlags()`.

## Side Effects
- Delegates to `FeatureFlagRepository`, which reads/writes `SharedPreferences` and queries Supabase `feature_flags` during background sync.

## Verification
- Run: `flutter test`
