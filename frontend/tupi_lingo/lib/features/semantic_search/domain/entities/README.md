# Semantic Search Domain Entities

## Overview
Defines immutable search query, search axis, result, and facet models for multi-axis Tupi vocabulary lookup.

## Interface
- `SearchAxis`: Enum (`lexical`, `translation`, `morphological`, `phonetic`, `cultural`) with `displayName` getter.
- `SearchQuery`: Immutable query (`rawQuery`, `enabledAxes`, `variantId`, `biomeFilter`, `categoryFilter`, `limit`) with `normalizedText`, `isEmpty`, and `copyWith`.
- `SearchResult`: Immutable match (`id`, `wordLabel`, `translationPt`, `score`, `matchingAxis`, `explanation`, `root`, `ipa`, `category`, `biome`, `variantId`) with `fromJson`, `toJson`.
- `SearchFacets`: Immutable filter facets (`biomes`, `categories`, `commonRoots`) with `SearchFacets.empty()`.

## Invariants
- `SearchQuery.normalizedText` trims and lowercases `rawQuery`.
- All entity classes are immutable (`@immutable` / `const` constructors).

## Side Effects
- None (pure domain models).

## Verification
- Run: `flutter test`
