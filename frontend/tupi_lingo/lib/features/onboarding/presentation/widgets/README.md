# Onboarding Presentation Widgets

## Overview
Reusable animated UI building blocks for the onboarding flow and guided coach-mark tour.

## Interface
- `MascotMood`: Enum (`idle`, `talking`, `happy`, `celebrating`, `thinking`).
- `MascotAvatar`: `StatefulWidget` rendering the vector-drawn Tupi mascot (`mood`, `size`, `animate`).
- `OnboardingProgressBar`: `StatelessWidget` displaying step completion progress across the onboarding flow.
- `SpeechBubble`: `StatefulWidget` with typewriter/animated dialogue rendering and custom tail painting (`_BubblePainter`).
- `Tupi3DButton`: `StatefulWidget` tactile 3D-styled CTA button with `Tupi3DButton.forest(...)` factory.

## Invariants
- `MascotAvatar` and `SpeechBubble` dispose their `AnimationController` and `Timer` resources in `dispose()`.
- Vector mascot rendering requires zero external image/network asset downloads.

## Side Effects
- `Tupi3DButton` plays tap audio via `AudioManager.instance.playTap()`.
- `SpeechBubble` schedules periodic `Timer` ticks for text reveal animation.

## Verification
- Run: `flutter test`
