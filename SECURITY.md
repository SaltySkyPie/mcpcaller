# Security policy

## Supported versions

`mcpcaller` follows semver. Security fixes go to the latest minor release line
(`1.x`). Older minor lines do not receive backports unless the issue is
critical and affects an actively-used release within the last 6 months.

| Version | Supported          |
|---------|--------------------|
| 1.x     | :white_check_mark: |
| < 1.0   | :x:                |

## Reporting a vulnerability

**Do not open a public GitHub issue for security reports.**

Instead, use GitHub's private vulnerability reporting:
<https://github.com/SaltySkyPie/mcpcaller/security/advisories/new>

Please include:

- A clear description of the vulnerability and its impact.
- Steps to reproduce (or a proof-of-concept).
- Any relevant version, OS, and Python details.
- Whether you've published, demonstrated, or shared the issue elsewhere.

You can expect:

- An acknowledgement within **3 business days**.
- A triage response (severity assessment + planned fix window) within
  **10 business days**.
- A patched release as soon as a fix is verified, with a coordinated
  disclosure date agreed with the reporter.

## Scope

In scope:

- Bugs that let unauthorised code, commands, or data flow across the trust
  boundaries `mcpcaller` enforces (token storage, OAuth flow integrity, the
  stdio/HTTP transport surface, schema validation).
- Bugs that cause `mcpcaller` to leak secrets (tokens, headers, request bodies)
  to logs, stdout, or third-party servers it shouldn't talk to.
- Cryptographic mistakes in the OAuth + PKCE implementation.

Out of scope:

- Vulnerabilities in upstream packages. Please report those upstream; we
  patch through Dependabot.
- DoS issues that require attacker-controlled config (e.g. pointing
  `mcpcaller` at a malicious server is not in scope — the user explicitly
  invoked it).
- Issues only reachable when the user has set `MCPCALLER_HOME` to a
  world-writable directory or otherwise overridden security defaults.
