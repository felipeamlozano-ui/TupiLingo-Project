# Legal Data

## Overview
Manages persistence and verification of user legal consent (Terms of Use and Privacy Policy acceptance) for the `legal` feature.

## Interface
- `LegalConsentService`: Singleton (`LegalConsentService.instance`) with `currentTermsVersion = '1.2.0'`.
  - `void init(SharedPreferences prefs)`
  - `Future<bool> checkConsentGiven()`
  - `Future<void> saveConsent({bool acceptedTerms = true, bool acceptedDisclaimer = true})`
  - `Future<bool> showConsentModalIfNeeded(BuildContext context)`

## Invariants
- Consent state is version-scoped to `currentTermsVersion` (`1.2.0`) via keys `legal_terms_accepted_v1_2` and `legal_disclaimer_accepted_v1_2`.
- `checkConsentGiven()` returns `true` only when both terms and disclaimer flags are persisted as accepted.

## Side Effects
- Reads and writes consent flags and timestamp (`legal_terms_accepted_at`) in `FlutterSecureStorage` and `SharedPreferences`.
- Logs persistence warnings via `AppLogger.w`.
- Pushes `TermsOfUseScreen` onto `Navigator` when consent has not yet been given.

## Verification
- Run: `flutter test`
