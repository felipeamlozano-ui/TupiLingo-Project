# Onboarding Data

## Overview
Handles local/remote onboarding persistence (drafts, completion flags, guided tour progress) and onboarding funnel analytics tracking.

## Interface
- `OnboardingAnalytics`: Static analytics facade (`logIntroStarted`, `logStepViewed`, `logMotivationSelected`, `logLevelSelected`, `logDailyGoalSelected`, `logDemoStarted`, `logDemoStepCompleted`, `logDemoFinished`, `logSignupPromptViewed`, `logReminderAnswered`, `logTourStarted`, `logTourCompleted`, `logTourSkipped`).
- `OnboardingRepository`: Singleton (`OnboardingRepository.instance`).
  - Drafts: `saveDraft(OnboardingDraft)`, `loadDraft()`, `clearDraft()`.
  - Completion & Tour flags: `isOnboardingCompleted([String? userId])`, `setOnboardingCompleted([String? userId])`, `isFullTourCompleted([String? userId])`, `setFullTourCompleted([String? userId])`, `resetTourStatus([String? userId])`, `isTourPart1Completed([String? userId])`, `setTourPart1Completed([String? userId])`, `isTourPart2Completed([String? userId])`, `setTourPart2Completed([String? userId])`.

## Invariants
- Per-user onboarding and tour keys are scoped by authenticated `Supabase.instance.client.auth.currentUser?.id` (defaulting to `'guest'`).
- Draft persistence is versioned under `tupilingo_onboarding_draft_v1`.

## Side Effects
- Reads and writes keys in `SharedPreferences`.
- Syncs tour completion status to the backend via `ApiClient` (`_syncTourProgressToBackend`).
- Dispatches analytics events through `AnalyticsService`.

## Verification
- Run: `flutter test`
