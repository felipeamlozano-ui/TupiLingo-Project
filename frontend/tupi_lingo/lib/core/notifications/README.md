# Core Notifications

## Overview
Local notification scheduling/display and Supabase real-time notification event bridge (`notification_service.dart`).

## Interface
- `NotificationService`: Singleton (`NotificationService.instance`).
  - `void Function(String title, String body, Map<String, dynamic>? payload)? onNotificationReceived`: Optional foreground callback.
  - `Future<void> initialize()`: Configures `FlutterLocalNotificationsPlugin`, requests Android notification permissions on non-web platforms, and subscribes to Supabase notifications if a session is active.
  - `Future<void> showNativeNotification(...)`: Displays an immediate local notification.
  - `Future<void> registerDeviceToken(String fcmToken)`: Registers the device push token and OS (`ios` / `android`) with Supabase.
  - `void dispose()`: Tears down active Supabase subscriptions/listeners.

## Invariants
- Platform-specific Android notification plugin resolution is guarded behind `!kIsWeb`.
- Real-time Supabase event listening requires an active `Supabase.instance.client.auth.currentSession`.

## Side Effects
- Requests OS notification permissions on mobile.
- Displays OS notifications via `FlutterLocalNotificationsPlugin`.
- Reads/writes push tokens and subscribes to real-time streams on `Supabase.instance.client`.

## Verification
- Run: `flutter analyze lib/core/notifications/notification_service.dart`
