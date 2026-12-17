# Core Telemetry

## Overview
Riverpod-managed runtime performance and network latency telemetry collector (`telemetry_service.dart`).

## Interface
- `TelemetryMetricSample`: Immutable snapshot (`fps`, `avgBuildMs`, `avgRasterMs`, `frameDropsPct`, `memoryMb`, `p95LatencyMs`, `deviceClass`, `timestamp`) with `toJson()`.
- `TelemetryState`: Immutable Riverpod state (`currentFps`, `avgBuildMs`, `avgRasterMs`, `memoryMb`, `networkLatencyMs`, `totalFrames`, `droppedFrames`, `history`, `isRecording`).
- `TelemetryService`: `Notifier<TelemetryState>` (plus Riverpod provider).
  - `void startMonitoring()`: Begins 2s sampling and 120s periodic flush timers.
  - `void stopMonitoring()`: Cancels active sampling and flush timers.
  - `void recordNetworkLatency(Duration duration)`: Updates recorded network latency metrics.
  - `Future<void> flushTelemetry()`: Posts buffered telemetry samples to the backend endpoint.

## Invariants
- Timers (`_sampleTimer`, `_flushTimer`) are cancelled on `stopMonitoring()` and provider disposal (`ref.onDispose`).

## Side Effects
- Runs periodic `Timer` instances (`2s` sample, `120s` flush), attaches to Flutter frame timing callbacks, and performs HTTP POST requests in `flushTelemetry()`.

## Verification
- Run: `flutter analyze lib/core/telemetry/telemetry_service.dart`
