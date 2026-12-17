# Auth Feature

## Overview
Handles learner authentication, multi-step onboarding registration, OTP verification, and password recovery via Supabase Auth with Django backend fallback.

## Subdirectories & Boundaries
- `presentation`: [./presentation/README.md](./presentation/README.md) - Login, registration wizard, OTP verification, recovery OTP, and password reset screens plus step/card widgets.
- `services`: [./services/README.md](./services/README.md) - `AuthService` integrating Supabase Auth, Django Captcha-bridge endpoints, and session cache invalidation.
