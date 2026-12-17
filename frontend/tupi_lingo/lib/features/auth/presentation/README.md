# Auth Presentation

## Overview
Implements the authentication and onboarding UI flows: email/Google sign-in, multi-step registration wizard, signup OTP verification, password recovery OTP verification, and password reset.

## Interface
- `LoginScreen` (`login.dart`): Email/password login, Google OAuth sign-in, and password recovery dialog.
- `RegisterScreen` (`register.dart`): Multi-step registration wizard (`_pageController`) with progress animation, onboarding draft loading, validation, and Google OAuth finalization.
- `OtpVerificationScreen` (`otp_verification.dart`): 6-digit signup OTP verification (`email`, `nivel`, `userName`, `userSource`) with resend cooldown timer and Django user synchronization.
- `RecoveryOtpScreen` (`recovery_otp.dart`): 6-digit password recovery OTP verification (`email`) with masked email display and resend cooldown timer.
- `ResetPasswordScreen` (`reset_password.dart`): Authenticated password update form that signs out the temporary recovery session afterwards.
- Subdirectories:
  - [./steps/README.md](./steps/README.md) - Stateless registration step views (`StepNameWidget`, `StepSourceWidget`, `StepLevelWidget`, `StepCredentialsWidget`).
  - [./widgets/README.md](./widgets/README.md) - Reusable registration cards and text input primitives.

## Invariants
- `ResetPasswordScreen` redirects to `/login` on startup if `Supabase.instance.client.auth.currentSession` is null.
- `RegisterScreen` enforces email format and password strength (minimum 8 characters with digits) before submitting, and handles existing accounts via confirmation dialog.
- `OtpVerificationScreen` and `RecoveryOtpScreen` cancel active resend `Timer` instances on `dispose`.

## Side Effects
- Calls `Supabase.instance.client.auth` (`onAuthStateChange`, `signInWithOAuth`, `verifyOTP`, `updateUser`, `signOut`) and `AuthService`.
- Performs HTTP requests to backend registration/onboarding endpoints (with `AppConfig.discoverWorkingBackendUrl()` / `refreshTunnelUrl()` fallback).
- Navigates across routes (`/`, `/login`, `/welcome`, and pushed screens) and renders `SnackBar`s and `AlertDialog`s.

## Verification
- Run: `flutter test`
