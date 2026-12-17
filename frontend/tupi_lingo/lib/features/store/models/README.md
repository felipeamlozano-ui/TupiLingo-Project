# Store Models

## Overview
Defines cosmetic store item categories and the `StoreItem` data model with JSON parsing and color resolution.

## Interface
- `CosmeticType`: Enum with `static CosmeticType fromString(String raw)` and `String toServerString()`.
- `StoreItem`: Immutable cosmetic item model with `const StoreItem(...)`, `factory StoreItem.fromJson(...)`, and `copyWith(...)`.

## Invariants
- `CosmeticType.fromString` and `toServerString()` maintain bidirectional mapping with backend cosmetic type identifiers.
- `StoreItem` hex color fields parse cleanly with safe fallback colors.

## Side Effects
- None (pure data models).

## Verification
- Run: `flutter test`
