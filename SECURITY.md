# Security Policy — MonkeyBot

MonkeyBot is local-first: it runs on your own machine and controls your own
Android emulator instances. It is not a hosted service, and no MonkeyBot
server holds your credentials.

## Supported versions

| Version | Supported |
| --- | --- |
| 0.6.x (current `main`) | ✅ |
| Older | ❌ — update first, then report |

## Reporting a vulnerability

Please do **not** open a public issue for a security problem.

Use GitHub's private vulnerability reporting on this repository
(**Security → Report a vulnerability**), or contact the maintainer
(AntonioRose-design) privately on Discord. Include: affected version
(`app/version.py` / the version pill in the UI), what an attacker can do,
and the smallest reproduction you have. You should get an acknowledgement
within a few days; please allow a reasonable fix window before disclosing.

## Operator hardening (read this before exposing MonkeyBot)

- **Never expose the MonkeyBot port to the internet.** It is designed for
  localhost / your LAN. If you need remote access, put it behind a VPN or
  an authenticated reverse proxy you control.
- **Set `DISCORD_ALLOWED_USER_IDS`.** If Discord sign-in is enabled and this
  allowlist is empty, *any* Discord account that completes OAuth gets a
  full beta session. Empty means open — set it to your own Discord user ID
  (comma-separated for a small trusted list).
- **Secrets live in `.env`, never in git.** `.env` is gitignored; start from
  `.env.example`. The beta access key is generated per install — do not
  share it, and rotate it if it leaks (delete it from `.env` and restart to
  regenerate).
- **Remote Discord commands require operator IDs**
  (`MONKEY_BOT_DISCORD_OPERATOR_IDS`). Leave the bot token unset if you do
  not use them.
- Shield/protection features are never paywalled or license-gated, by
  design. A report that a safety feature can be bypassed or disabled by a
  license state is treated as a security bug.

## Dependencies

CI installs only from the pinned `requirements.lock`. Dependency updates
arrive via Dependabot (see `.github/dependabot.yml`) and are reviewed like
code — the lockfile diff is the point. See `docs/CI_GATES.md`.
