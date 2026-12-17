# Core Platform

## Overview
Platform abstraction boundary (`platform_web_bridge.dart`) that dispatches web-specific initialization and request deduplication to `./web/README.md` when `kIsWeb == true`, while passing requests directly through on native targets.

## Interface
- `PlatformWebBridge`: Singleton (`PlatformWebBridge.instance`).
  - `Future<void> initialize()`: Initializes `WebEngineBootstrap` on web; no-op on native platforms.
  - `Future<T> executeRequest<T>({...})`: Deduplicates concurrent in-flight requests via `WebNetworkDeduplicator` on web, or executes the request directly on native platforms.
- Subdirectories:
  - [./web/README.md](./web/README.md) - Web-only engine bootstrap and network request deduplication.

## Invariants
- Native builds never invoke web-only bootstrap/deduplication state (`kIsWeb` guard).

## Side Effects
- Delegates to `WebEngineBootstrap.instance` and `WebNetworkDeduplicator.instance` when running on Flutter Web.

## Verification
- Run: `flutter analyze lib/core/platform/`
