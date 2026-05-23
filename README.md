# OpenClaw Thermal Exec Watchdog

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

This repository packages a conservative host-level thermal guard and leaked-task watchdog for OpenClaw-style `exec` workloads.

It is intentionally narrow:

- temperature risk must be confirmed before process scanning begins
- only a small class of orphaned temporary interpreter processes are considered
- sustained high CPU must be reconfirmed before termination
- the direct `openclaw-exec-watchdog.timer` unit is shipped but should remain disabled by default

## Repository layout

- `scripts/` — watchdog scripts
- `systemd/user/` — user-level systemd unit examples
- `docs/openclaw-thermal-exec-watchdog.md` — detailed behavior and operational notes
- `examples/` — public-safe sample state/log artifacts
- `CONTRIBUTING.md` — contribution guidelines
- `RELEASES.md` — release notes

## Included components

### Scripts

- `scripts/openclaw-thermal-watchdog.py`
- `scripts/openclaw-exec-watchdog.py`
- `scripts/openclaw-thermal-event-watch.sh`

### systemd user units

- `systemd/user/openclaw-thermal-watchdog.service`
- `systemd/user/openclaw-thermal-watchdog.timer`
- `systemd/user/openclaw-thermal-event-watch.service`
- `systemd/user/openclaw-exec-watchdog.service`
- `systemd/user/openclaw-exec-watchdog.timer`

## Requirements

- Linux with `/proc` and CPU thermal sensors under `/sys/class/hwmon` or `/sys/class/thermal`
- `python3`
- `systemd --user`
- `udevadm` for kernel thermal-event monitoring

## Default behavior

Recommended active units:

- enable `openclaw-thermal-watchdog.timer`
- enable `openclaw-thermal-event-watch.service`

Recommended inactive unit:

- keep `openclaw-exec-watchdog.timer` present but disabled unless you explicitly want direct periodic scans

## Installation example

Clone or place this repository somewhere stable, for example:

```bash
git clone https://github.com/hailangge/openclaw-process-monitor.git "$HOME/ProcessMonitor"
cd "$HOME/ProcessMonitor"
mkdir -p ~/.config/systemd/user
cp systemd/user/* ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now openclaw-thermal-watchdog.timer
systemctl --user enable --now openclaw-thermal-event-watch.service
systemctl --user disable --now openclaw-exec-watchdog.timer || true
```

The provided unit files assume the repository lives at `%h/ProcessMonitor` (`$HOME/ProcessMonitor`). If you install elsewhere, either adjust the unit files or override `OPENCLAW_PROCESS_MONITOR_INSTALL_ROOT`.

## Quick verification

```bash
python3 -m py_compile scripts/*.py
bash -n scripts/openclaw-thermal-event-watch.sh
systemd-analyze verify systemd/user/*.service systemd/user/*.timer
OPENCLAW_EXEC_WATCHDOG_DRY_RUN=1 python3 ./scripts/openclaw-exec-watchdog.py
```

## Main configuration knobs

Common base directory:

- `OPENCLAW_PROCESS_MONITOR_HOME` — defaults to `$HOME/.openclaw`

Thermal watchdog:

- `OPENCLAW_THERMAL_WATCHDOG_THRESHOLD_C` default `85`
- `OPENCLAW_THERMAL_WATCHDOG_RISK_MIN_AGE` default `900`
- `OPENCLAW_THERMAL_WATCHDOG_STATE`
- `OPENCLAW_THERMAL_WATCHDOG_LOG`
- `OPENCLAW_EXEC_WATCHDOG`

Exec watchdog:

- `OPENCLAW_EXEC_WATCHDOG_MIN_CPU` default `80`
- `OPENCLAW_EXEC_WATCHDOG_CONFIRM_SAMPLES` default `3`
- `OPENCLAW_EXEC_WATCHDOG_CONFIRM_INTERVAL` default `15`
- `OPENCLAW_EXEC_WATCHDOG_CPU_SAMPLE_WINDOW` default `1`
- `OPENCLAW_EXEC_WATCHDOG_RISK_MIN_AGE` default `600`
- `OPENCLAW_EXEC_WATCHDOG_TERM_GRACE` default `5`
- `OPENCLAW_EXEC_WATCHDOG_STATE`
- `OPENCLAW_EXEC_WATCHDOG_LOG`
- `OPENCLAW_EXEC_WATCHDOG_NOTIFY_CMD`
- `OPENCLAW_EXEC_WATCHDOG_WORKSPACES`
- `OPENCLAW_EXEC_WATCHDOG_DRY_RUN`

## Public release notes

- Review local notification integration before enabling termination in a live environment.
- Review `OPENCLAW_EXEC_WATCHDOG_WORKSPACES` for your own workspace layout.
- Sample artifacts under `examples/` are sanitized examples, not production captures.

See `docs/openclaw-thermal-exec-watchdog.md` for the full state machine and process filter details.
