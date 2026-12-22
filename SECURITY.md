# Security Policy

## Supported Versions

Security updates are applied only to the latest state of the `main` branch and current production release of **TupiLingo**.

| Component / Branch | Supported |
| :--- | :---: |
| `main` (current release) | ✅ |
| Older snapshots / APKs | ❌ |

---

## Security Scope

TupiLingo handles authentication, user progression, store operations, cloud tunnels, and AI/voice pipelines. High-priority security areas include:

- **Authentication & Enclave:** OTP flow, challenge-response (`PBKDF2+TOTP`), owner pinning, JWT/session handling, and authorization checks
- **API & CORS:** strict origin validation (no wildcard CORS in production), rate limiting, and input validation
- **Remote GPU / Colab Bridge:** authentication header (`X-Colab-Token`), secret isolation, and safe tunnel lifecycle (`*.trycloudflare.com`)
- **Secrets & Data Protection:** zero exposure of `.env`, Supabase/service keys, API tokens, or user data in client bundles, logs, or commits
- **Client / Offline Outbox:** safe local storage and integrity checks for lesson progression and purchases

---

## Reporting a Vulnerability

**Please do NOT open a public issue or post exploit details publicly.**

Report vulnerabilities privately via:
1. **GitHub Security Advisories** (`Security` tab → `Report a vulnerability`) on `felipeamlozano-ui/TupiLingo-Project`.
2. Include in your report:
   - Affected area (`frontend`, `backend`, `voice_pipeline`, `supabase`, `native`, or `infra`)
   - Commit hash or app version
   - Steps to reproduce / sanitized proof of concept (no real user data or live credentials)
   - Estimated impact and remediation suggestion (if available)

### Response Targets
- **Acknowledgment:** within 72 hours
- **Triage:** within 7 days
- **Remediation:** prioritized according to severity before any public disclosure

Please note that unauthorized testing against production users, denial-of-service attacks, or data exfiltration are strictly prohibited.
