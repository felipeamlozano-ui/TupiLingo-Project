# Auth Services

## Overview
Encapsulates authentication operations (email/password login, sign-up, password recovery, and verification code resend) using Supabase Auth with automatic Django backend bridge fallback when Captcha blocks direct client requests.

## Interface
- `AuthService` (`auth_service.dart`):
  - `static String getAuthRedirectUrl()` -> `String`
  - `signInWithEmailPassword({required String email, required String password})` -> `Future<void>`
  - `signUpWithEmailPassword({required String name, required String email, required String password, String? source, String? level})` -> `Future<User?>`
  - `recoverPassword(String email)` -> `Future<void>`
  - `resendVerificationCode({required String email, OtpType type = OtpType.signup})` -> `Future<void>`

## Invariants
- Validates non-empty credentials (and minimum 6-character password on sign-up) before contacting Supabase or Django.
- Translates Supabase/GoTrue errors into localized Portuguese `AuthException` messages and detects empty `identities` on `signUp` to prevent duplicate-account deadlocks.
- Clears user-scoped caches on every successful login or sign-up.

## Side Effects
- Calls `Supabase.instance.client.auth` (`signInWithPassword`, `signUp`, `setSession`, `resetPasswordForEmail`, `resend`).
- Falls back to HTTP `POST` requests against `${AppConfig.backendBaseUrl}/api/v1/auth/{login,register,recover-password,resend-code}` on Captcha errors.
- Clears `ApiCacheManager.instance`, invalidates `DashboardRepositoryImpl`, clears `StoreService.instance`, and logs via `debugPrint`.

## Verification
- Run: `flutter test`
