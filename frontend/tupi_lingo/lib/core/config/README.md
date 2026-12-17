# Core Config

## Overview
Runtime backend URL configuration, health verification, and dynamic tunnel discovery (`app_config.dart`).

## Interface
- `AppConfig`: Static configuration utility.
  - `fallbackTunnelConfigUrl`, `flyProductionUrl`, `railwayProductionUrl`: Constant fallback endpoints.
  - `static String get backendBaseUrl`: Resolves active backend base URL from `dotenv.env['API_URL']`, HTTPS web origin, or platform-aware localhost/production defaults.
  - `static Future<bool> checkHealth(String url, {Duration timeout})`: Probes `<url>/api/health/` via HTTP GET.
  - `static Future<String?> refreshTunnelUrl()`: Fetches dynamic tunnel JSON from Supabase Storage (`fallbackTunnelConfigUrl`), deduplicated on web via `WebNetworkDeduplicator`, and validates its `/api/health/`.
  - `static Future<String> discoverWorkingBackendUrl()`: Probes candidate URLs (saved preference, `.env`, local hosts on non-web) and falls back to `refreshTunnelUrl()` / `flyProductionUrl`.

## Invariants
- Returned URLs have trailing slashes stripped.
- A discovered tunnel URL is only retained in `dotenv.env['API_URL']` and `SharedPreferences` if `checkHealth` succeeds; unreachable cached tunnel URLs are cleared.

## Side Effects
- Mutates `dotenv.env['API_URL']` in memory.
- Reads and writes `SharedPreferences` (`cached_tunnel_url` / backend URL cache).
- Performs HTTP GET requests to `/api/health/` and Supabase public storage.

## Verification
- Run: `flutter analyze lib/core/config/app_config.dart`
