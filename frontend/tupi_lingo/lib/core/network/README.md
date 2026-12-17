# Core Network

## Overview
Resilient HTTP networking layer providing authenticated API requests with circuit breaking and token refresh (`api_client.dart`), encrypted stale-while-revalidate caching (`api_cache_manager.dart`), cryptographically signed offline lesson submission queuing (`lesson_outbox_service.dart`), and TLS-pinned `dart:io` HTTP transport (`pinned_http_client.dart`).

## Interface
- `SessionExpiredException`: Exception thrown when JWT refresh fails definitively.
- `ApiClient`:
  - `static const Duration defaultTimeout` (30s), `static bool get isCircuitOpen`.
  - `get`, `getCached`, `post`, `put`, `delete`: Authenticated HTTP helpers using `AppConfig.backendBaseUrl`, `SessionManager`, `PlatformWebBridge`, and `ApiCacheManager`.
- `ApiCacheManager`: Singleton (`ApiCacheManager.instance`).
  - `getCachedResponse`, `saveResponse`, `invalidate`, `clearAll`, `clearCache`, `getStaleWhileRevalidate`.
- `LessonOutboxItem`: Serializable offline lesson payload (`id`, `userId`, `licaoId`, `acertos`, `totalExercicios`, `tempoSegundos`, `bonusExploracaoXp`, `xpGanho`, `timestamp`, `nonce`, `signature`).
- `LessonOutboxService`: Singleton (`LessonOutboxService.instance`).
  - `ValueNotifier<int> pendingCountNotifier`, `getPendingItems()`, `enqueueCompletedLesson(...)`, `syncPendingLessons()`.
- `PinnedHttpClient`:
  - `static bool strictPinningEnabled`, `static HttpClient getClient()`, `static Future<T> getProtobuf<T>(...)`.

## Invariants
- `ApiClient` opens a temporary circuit breaker after consecutive network failures and attempts one Supabase `refreshSession()` on HTTP `401` before throwing `SessionExpiredException`.
- `ApiCacheManager` namespaces cache entries by active Supabase user ID and encrypts bodies via `CryptoEngine.instance.encryptAesGcm`.
- `LessonOutboxService` signs each queued lesson with a fresh nonce and `CryptoEngine.instance.signOutboxLesson`, persisting the encrypted queue in `SharedPreferences`.

## Side Effects
- Performs HTTP/TLS network I/O (`http.Client`, `dart:io` `HttpClient`), Supabase auth session refreshes, and encrypted `SharedPreferences` reads/writes.

## Verification
- Run: `flutter analyze lib/core/network/`
