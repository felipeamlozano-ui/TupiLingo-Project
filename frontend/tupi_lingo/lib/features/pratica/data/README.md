# Pratica Data

## Overview
Provides offline-first outbox queueing and batch synchronization for thematic practice interactions.

## Interface
- `ThematicOutboxService`: Singleton (`ThematicOutboxService.instance`).
  - `Future<void> enqueueInteraction(Map<String, dynamic> interaction)`
  - `Future<List<Map<String, dynamic>>> getPending(String sessionId)`
  - `Future<void> clearSession(String sessionId)`
  - `Future<Map<String, dynamic>?> syncBatch({required String sessionId, required String baseUrl})`

## Invariants
- Pending interactions are keyed by `session_id` inside `SharedPreferences` under `tupilingo_thematic_outbox_queue`.
- `clearSession(sessionId)` is invoked only after `syncBatch` receives HTTP `200` with `success == true`.

## Side Effects
- Reads and writes JSON-encoded queue entries in `SharedPreferences`.
- Sends `POST` requests to `$baseUrl/api/v1/pratica/sincronizar-lote/` via `ApiClient.post`.

## Verification
- Run: `flutter test`
