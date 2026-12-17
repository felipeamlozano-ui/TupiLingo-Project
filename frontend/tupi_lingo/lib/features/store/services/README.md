# Store Services

## Overview
Manages the cosmetics store catalog, Conchas balance, purchases, equipped cosmetics state, and offline-resilient local/secure caching.

## Interface
- `StoreCatalogResult`: Immutable catalog fetch result wrapper.
- `StorePurchaseResult`: Immutable purchase outcome wrapper.
- `StoreService`: Singleton (`StoreService.instance`) with `equippedCosmeticsNotifier` (`ValueNotifier<Map<String, String>>`), `defaultEquippedMap`, `canonicalCatalogJson`, and `getInitialCanonicalItems()`.
  - `void init(SharedPreferences prefs)`
  - `void clearUserCache()`
  - `List<StoreItem> getCachedItems()`
  - `Future<StoreCatalogResult> fetchCatalog()`
  - `Future<StoreCatalogResult> getLocalCatalogFallback()`
  - `Future<StorePurchaseResult> purchaseCosmetic(String itemId)`
  - `Future<bool> equipCosmetic(String itemId)`
  - `Future<String?> getEquippedCosmetic(String type)`

## Invariants
- Cache keys in `SharedPreferences` and `SecureVault` are scoped by the current Supabase user ID.
- Default starter cosmetics (`theme_floresta_jade`, `avatar_arara`, `frame_madeira`) remain unlocked in `defaultEquippedMap` even offline.

## Side Effects
- Calls backend store endpoints (`/api/v1/store/catalog/`, purchase/equip endpoints) via `ApiClient`.
- Reads and writes unlocked IDs, equipped cosmetics, Conchas balance, and store signature in `SharedPreferences` and `SecureVault`.
- Updates `equippedCosmeticsNotifier` to live-update theme/avatar/frame across the app.

## Verification
- Run: `flutter test`
