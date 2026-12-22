# Accessibility Statement — TupiLingo

**TupiLingo** is committed to making the learning of **Old Tupi (Tupi Antigo)** accessible to as many people as possible, including learners using assistive technologies, screen readers, keyboard navigation, and mobile accessibility settings.

---

## 1. Conformance Status & Standards

Our goal is to align TupiLingo's Flutter application, web client, and landing page with **WCAG 2.1 Level AA** guidelines. We maintain an automated accessibility suite (`a11y`) covering contrast, semantic labels, touch-target sizes, and focus handling.

---

## 2. Supported Environments & Features

- **Platforms:** Android, Web (modern Chromium/Firefox/Safari browsers), and desktop landing page (`docs/` / `landing-page/`).
- **Screen readers:** Semantic labeling targeted at TalkBack (Android), VoiceOver (iOS/macOS), and NVDA/VoiceOver on the web.
- **Visual accessibility:** High-contrast typography, scalable font sizes respecting system text-scaling settings, and clear focus indicators.
- **Interactive controls:** Accessible labels and minimum touch-target sizing for lesson controls, navigation tabs, and store actions.
- **Audio & phonetic learning:** Written Tupi orthography, Portuguese translations, and IPA/phonetic text accompany audio exercises so content remains usable without audio playback.

---

## 3. Known Limitations

Because TupiLingo is under active development, some areas may still present barriers:
- **Neural/synthetic Tupi voice recordings:** Certain words and phrases are still undergoing phonetic validation and acoustic refinement; text and phonetic transcriptions are provided alongside audio.
- **Complex interactive views:** Historical maps and 3D/wgpu visual modules may have limited screen-reader parity while accessible alternatives are being expanded.
- **Third-party integrations:** External authentication or payment/tunnel dialogs depend on their respective providers' accessibility compliance.

---

## 4. Reporting Accessibility Barriers

If you encounter an accessibility barrier while using TupiLingo, please let us know so we can prioritize a fix:

1. Open an issue using the [Bug Report template](.github/ISSUE_TEMPLATE/bug_report.yml) and select **`Frontend (Flutter)`** (or mention **`[a11y]`** in the title).
2. Include:
   - Screen, lesson, or URL where the barrier occurred
   - Device, OS, browser, and assistive technology (e.g., TalkBack, NVDA, VoiceOver, zoom level)
   - Brief description of the barrier and expected behavior

We aim to acknowledge accessibility reports within **72 hours** and address confirmed critical barriers in upcoming releases.

---

*Co-authored by **Felipe A. M. Lozano**, **Rafael Nuintin**, and **Daniel Godoi de Moraes** — Copyright (c) 2026 All rights reserved ([LICENSE](LICENSE)).*
