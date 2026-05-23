# Contributing

Thanks for your interest in improving this repository.

## Scope

This project intentionally focuses on a narrow safety guard for OpenClaw-style `exec` workloads. Changes that broaden the process-kill scope or weaken the temperature/CPU confirmation gates should be treated as security-sensitive and explained clearly in pull requests.

## Development checklist

- Keep `openclaw-exec-watchdog.timer` shipped but disabled by default.
- Preserve the temperature-first trigger model unless there is a strong, documented reason to change it.
- Avoid committing private paths, usernames, hostnames, tokens, or unreviewed logs/state artifacts.
- Prefer configuration through environment variables over hard-coded local paths.

## Validation

Before opening a PR, run the smallest relevant checks for your change, for example:

```bash
python3 -m py_compile scripts/*.py
bash -n scripts/openclaw-thermal-event-watch.sh
systemd-analyze verify systemd/user/*.service systemd/user/*.timer
```

If you touch examples or docs, re-check that they are safe for public release.

## Pull requests

Please describe:

- what changed
- why it is needed
- whether watchdog behavior or kill criteria changed
- any operational migration notes
