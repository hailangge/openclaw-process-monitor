# Release Notes

## 0.1.0

Initial public release.

Includes:

- temperature-gated OpenClaw exec watchdog scripts
- user-level systemd unit examples
- operational documentation and public-safe sample artifacts
- configurable install root and state/log locations

Notes:

- `openclaw-exec-watchdog.timer` is included for operators who explicitly want direct periodic scans, but it is intentionally not recommended for default enablement.
- Review local notification commands and workspace prefixes before production use.
