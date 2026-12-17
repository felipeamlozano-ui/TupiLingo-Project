# features

## Overview
Feature modules for the TupiLingo Flutter application, organized by domain and user workflow.

## Subdirectories & Boundaries
- [adaptive_leveling](./adaptive_leveling/README.md) - Adaptive proficiency feature combining IRT 3PL, BKT, and Ebbinghaus decay policies.
- [adaptive_srs](./adaptive_srs/README.md) - Adaptive spaced-repetition feature scheduling thematic contextual review sessions.
- [admin](./admin/README.md) - Admin content management and Platform Suite developer/security consoles.
- [analytics](./analytics/README.md) - Deterministic A/B experiment bucketing and in-memory analytics event logger.
- [assessment](./assessment/README.md) - Onboarding placement assessment feature.
- [auth](./auth/README.md) - Learner authentication and onboarding registration feature.
- [cultural_narrative](./cultural_narrative/README.md) - Historical/cultural Tupi narrative engine triggered by progression milestones.
- [curriculum](./curriculum/README.md) - Curriculum DAG modeling, prerequisite unlocking, and territory progression state.
- [dashboard](./dashboard/README.md) - Learner progress analytics dashboard feature.
- [feature_flags](./feature_flags/README.md) - Offline-first feature flags system with local overrides and Supabase remote sync.
- [home](./home/README.md) - Core learner workspace feature for the interactive trail, chests, cultural guides, and practice.
- [knowledge_graph](./knowledge_graph/README.md) - Semantic Knowledge Graph V2 feature connecting linguistic, cultural, and territorial concepts.
- [legal](./legal/README.md) - Legal compliance, terms presentation, and consent persistence.
- [lesson](./lesson/README.md) - Interactive Tupi lesson player and exercise views.
- [linguistic_evolution](./linguistic_evolution/README.md) - Historical Tupi-Guarani language tree and ancestry tracer.
- [linguistic_morphology](./linguistic_morphology/README.md) - Morphological parsing, validation, derivation, similarity, and rule caching for Old Tupi.
- [onboarding](./onboarding/README.md) - First-time user onboarding flow, preference capture, demo lesson, and guided tour.
- [phonology](./phonology/README.md) - Tupi phonological modeling, IPA transcription, and phonetic similarity.
- [pratica](./pratica/README.md) - Thematic practice sessions with offline-resilient batch syncing.
- [profile](./profile/README.md) - Learner profile stats, streaks, level progression, and achievement showcase.
- [rewards](./rewards/README.md) - Indigenous artifact rewards and animated Marajoara reward chest UI.
- [semantic_search](./semantic_search/README.md) - Multi-axis Tupi vocabulary search, prefix autocomplete, and Supabase dictionary sync.
- [settings](./settings/README.md) - Application settings persistence and UI configuration screen.
- [store](./store/README.md) - In-app Conchas cosmetics store (themes, avatars, frames).
