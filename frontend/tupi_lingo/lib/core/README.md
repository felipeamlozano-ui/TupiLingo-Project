# Core Infrastructure

## Overview
Shared foundational infrastructure for the TupiLingo Flutter client, organized into focused packages for algorithms, audio, configuration, logging, networking, notifications, platform bridges, protobuf models, security, device services, progression state, telemetry, theming, utilities, and reusable UI widgets. Empty placeholder directories (`audit`, `memory`, `render`, `routing`) currently contain no Dart sources.

## Subdirectories & Boundaries
- Algorithms: [./algorithms/README.md](./algorithms/README.md) - 2D spatial quad-tree indexing (`SpatialQuadTree<T>`, `SpatialItem<T>`) for hit-testing and region queries.
- Audio: [./audio/README.md](./audio/README.md) - Low-latency preloaded SFX singleton (`AudioManager`) with pooled tap playback.
- Config: [./config/README.md](./config/README.md) - Runtime backend URL resolution, health probing, and Supabase tunnel discovery (`AppConfig`).
- Logging: [./logging/README.md](./logging/README.md) - AES-GCM encrypted ring-buffer logger (`AppLogger`, `EncryptedLogEntry`, `LogLevel`).
- Network: [./network/README.md](./network/README.md) - Authenticated HTTP client with circuit breaker/retry (`ApiClient`), encrypted SWR cache (`ApiCacheManager`), signed offline outbox (`LessonOutboxService`), and TLS-pinned client (`PinnedHttpClient`).
- Notifications: [./notifications/README.md](./notifications/README.md) - Local native notifications and Supabase real-time/device-token sync (`NotificationService`).
- Platform: [./platform/README.md](./platform/README.md) - Cross-platform execution bridge (`PlatformWebBridge`) delegating to web-only helpers in `./web/README.md`.
- Proto: [./proto/README.md](./proto/README.md) - Generated Protobuf message contracts (`UserProfileMessage`, `UserLessonProgressMessage`, `QuizItemMessage`, `QuizBlockMessage`).
- Security: [./security/README.md](./security/README.md) - AES-256-GCM/HMAC crypto (`CryptoEngine`), secure key storage (`SecureVault`), Supabase session mirroring (`SessionManager`), device integrity auditing (`SecurityGuard`), and developer enclave unlock state (`DeveloperEnclaveSession`).
- Services: [./services/README.md](./services/README.md) - First-run OS permission prompts and device locale resolution (`DevicePermissionsAndLocaleService`).
- State: [./state/README.md](./state/README.md) - Lightweight global progression change broadcaster (`AppProgressionNotifier`).
- Telemetry: [./telemetry/README.md](./telemetry/README.md) - Frame/memory/latency sampling and periodic telemetry flushing (`TelemetryService`, `TelemetryState`, `TelemetryMetricSample`).
- Theme: [./theme/README.md](./theme/README.md) - Light/dark `ThemeData`, `ThemeNotifier`, and palette accessors (`AppTheme`, `AppColors`).
- Utils: [./utils/README.md](./utils/README.md) - Deterministic/deranged Fisher-Yates shuffling helpers (`StableShuffle`).
- Widgets: [./widgets/README.md](./widgets/README.md) - Reusable UI badges, buttons, cards, and cosmetic avatar renderer (`TupiButton`, `TupiCard`, `ConchasCounterBadge`, `StreakFlameBadge`, `UserAvatarWidget`).
