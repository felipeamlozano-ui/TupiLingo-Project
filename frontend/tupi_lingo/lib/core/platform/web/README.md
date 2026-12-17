# Core Platform Web

## Overview
Flutter Web runtime utilities for engine bootstrapping (`web_engine_bootstrap.dart`) and concurrent network request deduplication (`web_network_deduplicator.dart`).

## Interface
- `WebEngineBootstrap`: Singleton (`WebEngineBootstrap.instance`).
  - `Future<void> initialize()`: Idempotent web-only initialization (`kIsWeb && !_isInitialized`).
  - `Map<String, dynamic> getWebMetrics()`: Returns web runtime/performance metrics (empty map when `!kIsWeb`).
- `WebNetworkDeduplicator`: Singleton (`WebNetworkDeduplicator.instance`).
  - `Future<T> execute<T>({...})`: Coalesces identical concurrent async requests by key so only one network call runs at a time.
  - `void clear()`: Clears tracked in-flight requests.

## Invariants
- All `WebEngineBootstrap` operations short-circuit safely when `!kIsWeb`.
- `WebNetworkDeduplicator.execute` guarantees in-flight keys are cleaned up after completion or error.

## Side Effects
- Maintains an in-memory map of active `Future`s in `WebNetworkDeduplicator` and inspects web engine state on initialization.

## Verification
- Run: `flutter analyze lib/core/platform/web/`
