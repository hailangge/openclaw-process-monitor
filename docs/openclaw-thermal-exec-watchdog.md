# OpenClaw Thermal Exec Watchdog

This is a host-level safety guard for leaked OpenClaw `exec` child processes that can burn CPU long enough to heat the machine.

It is intentionally conservative: temperature risk must be confirmed first, and process termination is limited to narrow OpenClaw temporary interpreter orphans.

## Why this exists

An orphaned inline interpreter process can be left behind by an `exec` workload and peg CPU long enough to heat the machine. This repository packages a local operational guardrail for that class of failure. It is not a full upstream fix for process-tree cleanup.

## Public release scope

This repository is meant to be usable as a standalone operational safeguard. It does not include OpenClaw itself, and it does not claim to fix every runaway-process scenario. The kill scope is intentionally narrow.

## Repository paths

Scripts:

- `scripts/openclaw-thermal-watchdog.py`
- `scripts/openclaw-exec-watchdog.py`
- `scripts/openclaw-thermal-event-watch.sh`

User systemd units:

- `systemd/user/openclaw-thermal-watchdog.service`
- `systemd/user/openclaw-thermal-watchdog.timer`
- `systemd/user/openclaw-thermal-event-watch.service`
- `systemd/user/openclaw-exec-watchdog.service`
- `systemd/user/openclaw-exec-watchdog.timer`

Important: `openclaw-exec-watchdog.timer` is intentionally shipped but should remain disabled by default. The exec watchdog should normally be called only by the thermal gate.

## Current status commands

```bash
systemctl --user status openclaw-thermal-watchdog.timer
systemctl --user status openclaw-thermal-event-watch.service
systemctl --user status openclaw-exec-watchdog.service
systemctl --user list-timers openclaw-thermal-watchdog.timer
```

## High-level logic

There are two trigger sources:

1. **Low-frequency timer**
   - `openclaw-thermal-watchdog.timer`
   - Runs every 15 minutes.
   - Reads temperature only.

2. **Kernel thermal event monitor**
   - `openclaw-thermal-event-watch.service`
   - Runs `udevadm monitor --kernel --subsystem-match=thermal`.
   - On an event, it calls the same thermal watchdog script.

Both sources share the same thermal risk state file, by default under:

```text
$HOME/.openclaw/state/openclaw-thermal-watchdog.json
```

So a timer observation and a kernel event can confirm each other. There is no separate callback-only state.

## Thermal risk state machine

Threshold defaults:

- temperature threshold: `85°C`
- risk minimum age: `15 minutes` / `900s`

State flow:

1. Thermal watchdog samples CPU/package temperature.
2. If temperature is below `85°C`:
   - clear existing thermal risk, if any;
   - do not scan processes.
3. If temperature is `>=85°C` and no thermal risk exists:
   - record a risk entry with `first_seen`, temperature, source, and sensor detail;
   - do not scan processes;
   - do not kill anything.
4. If temperature is `>=85°C` and a thermal risk already exists:
   - if risk age is less than 15 minutes: retain/update risk, no process scan;
   - if risk age is at least 15 minutes: invoke `openclaw-exec-watchdog.py` in thermal-trigger mode.

This means kernel thermal events do **not** immediately kill anything. They only go through the same state machine.

## Exec watchdog process filter

`openclaw-exec-watchdog.py` only considers processes that match all of these conditions:

- same user as the watchdog service
- environment contains `OPENCLAW_SHELL=exec`
- process is orphaned to PID 1 or user `systemd`
- cwd starts with one of the configured workspace prefixes (default `/mnt/data/workspace-`)
- command is a temporary interpreter invocation, such as:
  - `python -`
  - `python -c ...`
  - `node -e ...`
  - similar Ruby/Perl/PHP eval/stdin forms

This avoids touching normal long-running services such as gateways, databases, containers, and ordinary interactive shells.

## CPU confirmation before termination

Even after thermal risk is confirmed, the exec watchdog still does not kill immediately.

For each candidate process:

1. Take a CPU sample.
2. If it is below `80%`, skip.
3. If it is at or above `80%`, take confirmation samples:
   - 3 samples total in the confirmation phase
   - about 15 seconds apart
4. Kill only if all confirmation samples remain `>=80%`.

Termination path:

- send `SIGTERM`
- wait 5 seconds
- if still alive, send `SIGKILL`

## Notifications

If a process is terminated, the script can send a notification through `OPENCLAW_EXEC_WATCHDOG_NOTIFY_CMD`.

The notification includes:

- PID
- working directory
- command line
- trigger reason, including temperature and CPU samples
- termination result (`SIGTERM`, `SIGKILL`, permission failure, etc.)
- log path

## Logs and state

Default locations:

```text
$HOME/.openclaw/logs/openclaw-thermal-watchdog.log
$HOME/.openclaw/logs/openclaw-thermal-event-watch.log
$HOME/.openclaw/logs/openclaw-exec-watchdog.log
$HOME/.openclaw/state/openclaw-thermal-watchdog.json
$HOME/.openclaw/state/openclaw-exec-watchdog.json
```

Override the base directory with:

```bash
OPENCLAW_PROCESS_MONITOR_HOME=/some/path
```

## Configuration knobs

Thermal watchdog environment variables:

- `OPENCLAW_PROCESS_MONITOR_HOME`
- `OPENCLAW_PROCESS_MONITOR_INSTALL_ROOT`
- `OPENCLAW_THERMAL_WATCHDOG_THRESHOLD_C` default `85`
- `OPENCLAW_THERMAL_WATCHDOG_RISK_MIN_AGE` default `900`
- `OPENCLAW_THERMAL_WATCHDOG_STATE`
- `OPENCLAW_THERMAL_WATCHDOG_LOG`
- `OPENCLAW_EXEC_WATCHDOG`

Exec watchdog environment variables:

- `OPENCLAW_PROCESS_MONITOR_HOME`
- `OPENCLAW_EXEC_WATCHDOG_MIN_CPU` default `80`
- `OPENCLAW_EXEC_WATCHDOG_CONFIRM_SAMPLES` default `3`
- `OPENCLAW_EXEC_WATCHDOG_CONFIRM_INTERVAL` default `15`
- `OPENCLAW_EXEC_WATCHDOG_CPU_SAMPLE_WINDOW` default `1`
- `OPENCLAW_EXEC_WATCHDOG_RISK_MIN_AGE` default `600`
- `OPENCLAW_EXEC_WATCHDOG_TERM_GRACE` default `5`
- `OPENCLAW_EXEC_WATCHDOG_LOG`
- `OPENCLAW_EXEC_WATCHDOG_NOTIFY_CMD`
- `OPENCLAW_EXEC_WATCHDOG_WORKSPACES`
- `OPENCLAW_EXEC_WATCHDOG_DRY_RUN`

## Operational notes

- This is implemented with **systemd user units**, not OpenClaw timers.
- Reason: this is host-level protection and should still run if OpenClaw itself is unhealthy.
- The direct process-scan timer is intentionally disabled by default; temperature is the gate.
- Kernel thermal events are useful but not sufficient for custom thresholds. The periodic thermal timer is the reliable path for the custom threshold.

## Disable / enable

Disable all protection:

```bash
systemctl --user disable --now openclaw-thermal-watchdog.timer
systemctl --user disable --now openclaw-thermal-event-watch.service
```

Re-enable:

```bash
systemctl --user enable --now openclaw-thermal-watchdog.timer
systemctl --user enable --now openclaw-thermal-event-watch.service
systemctl --user disable --now openclaw-exec-watchdog.timer || true
```

Run one manual thermal check:

```bash
OPENCLAW_THERMAL_WATCHDOG_TRIGGER_SOURCE=manual \
  /usr/bin/env python3 ./scripts/openclaw-thermal-watchdog.py
```

For direct exec-watchdog testing, prefer dry-run configuration and log inspection before allowing termination in a live environment.
