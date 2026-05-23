#!/usr/bin/env python3
"""Kill leaked high-CPU OpenClaw exec stdin/eval interpreter processes.

Two-stage policy:
1. Every timer run, measure each narrow OpenClaw-exec orphan candidate once.
2. If a PID is above threshold, put it on the risk list.
3. On a later timer run, if the same PID/start-time is still above threshold,
   take three 15-second-spaced confirmation samples. Kill only if all pass.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

MIN_CPU = float(os.environ.get("OPENCLAW_EXEC_WATCHDOG_MIN_CPU", "80"))
CONFIRM_SAMPLES = int(os.environ.get("OPENCLAW_EXEC_WATCHDOG_CONFIRM_SAMPLES", "3"))
CONFIRM_INTERVAL = float(os.environ.get("OPENCLAW_EXEC_WATCHDOG_CONFIRM_INTERVAL", "15"))
CPU_SAMPLE_WINDOW = float(os.environ.get("OPENCLAW_EXEC_WATCHDOG_CPU_SAMPLE_WINDOW", "1"))
RISK_MIN_AGE = float(os.environ.get("OPENCLAW_EXEC_WATCHDOG_RISK_MIN_AGE", "600"))  # seconds; timer is 20m, this avoids same-run escalation
CLK_TCK = os.sysconf(os.sysconf_names.get("SC_CLK_TCK", "SC_CLK_TCK"))
TERM_GRACE = float(os.environ.get("OPENCLAW_EXEC_WATCHDOG_TERM_GRACE", "5"))
DEFAULT_BASE_DIR = Path(os.environ.get("OPENCLAW_PROCESS_MONITOR_HOME", str(Path.home() / ".openclaw")))
STATE_PATH = Path(os.environ.get("OPENCLAW_EXEC_WATCHDOG_STATE", str(DEFAULT_BASE_DIR / "state" / "openclaw-exec-watchdog.json")))
LOG_PATH = Path(os.environ.get("OPENCLAW_EXEC_WATCHDOG_LOG", str(DEFAULT_BASE_DIR / "logs" / "openclaw-exec-watchdog.log")))
NOTIFY_CMD = os.environ.get("OPENCLAW_EXEC_WATCHDOG_NOTIFY_CMD", "")
NOTIFY_TIMEOUT = float(os.environ.get("OPENCLAW_EXEC_WATCHDOG_NOTIFY_TIMEOUT", "30"))
DRY_RUN = os.environ.get("OPENCLAW_EXEC_WATCHDOG_DRY_RUN", "0") == "1"
THERMAL_TRIGGER = os.environ.get("OPENCLAW_EXEC_WATCHDOG_THERMAL_TRIGGER", "0") == "1"
TRIGGER_REASON = os.environ.get("OPENCLAW_EXEC_WATCHDOG_TRIGGER_REASON", "manual/process-watchdog")
WORKSPACE_PREFIXES = tuple(p for p in os.environ.get("OPENCLAW_EXEC_WATCHDOG_WORKSPACES", "/mnt/data/workspace-").split(":") if p)


def log(msg: str) -> None:
    ts = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
    line = f"{ts} {msg}"
    print(line)
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with LOG_PATH.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception as e:
        print(f"log-write-failed: {e}", file=sys.stderr)


def read_bytes(path: Path, limit: int = 1_000_000) -> bytes:
    try:
        with path.open("rb") as f:
            return f.read(limit)
    except Exception:
        return b""


def read_text(path: Path) -> str:
    return read_bytes(path).decode("utf-8", "replace").strip()


def load_state() -> dict[str, Any]:
    try:
        data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            pids = data.get("pids")
            if not isinstance(pids, dict):
                data["pids"] = {}
            return data
    except Exception:
        pass
    return {"pids": {}}


def save_state(state: dict[str, Any]) -> None:
    try:
        STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = STATE_PATH.with_suffix(STATE_PATH.suffix + ".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
        tmp.replace(STATE_PATH)
    except Exception as e:
        log(f"state-write-failed: {e}")


def proc_cpu_ticks(pid: int) -> int | None:
    raw = read_text(Path(f"/proc/{pid}/stat"))
    try:
        after_comm = raw.rsplit(")", 1)[1].strip()
        fields = after_comm.split()
        return int(fields[11]) + int(fields[12])  # stat fields 14 + 15
    except Exception:
        return None


def measured_cpu(pid: int, window: float = CPU_SAMPLE_WINDOW) -> float | None:
    before = proc_cpu_ticks(pid)
    if before is None:
        return None
    start = time.monotonic()
    time.sleep(max(0.1, window))
    after = proc_cpu_ticks(pid)
    if after is None:
        return None
    elapsed_wall = max(0.001, time.monotonic() - start)
    return ((after - before) / CLK_TCK) / elapsed_wall * 100.0


def confirm_high_cpu(pid: int) -> list[float]:
    samples: list[float] = []
    for idx in range(CONFIRM_SAMPLES):
        cpu = measured_cpu(pid)
        if cpu is None:
            log(f"confirm pid={pid} sample={idx + 1}/{CONFIRM_SAMPLES} gone")
            return samples
        samples.append(cpu)
        log(f"confirm pid={pid} sample={idx + 1}/{CONFIRM_SAMPLES} cpu={cpu:.1f} threshold={MIN_CPU}")
        if cpu < MIN_CPU:
            return samples
        if idx < CONFIRM_SAMPLES - 1:
            time.sleep(CONFIRM_INTERVAL)
    return samples


def proc_uid(pid: int) -> int | None:
    try:
        return os.stat(f"/proc/{pid}").st_uid
    except Exception:
        return None


def cmdline(pid: int) -> list[str]:
    raw = read_bytes(Path(f"/proc/{pid}/cmdline"))
    return [p.decode("utf-8", "replace") for p in raw.split(b"\0") if p]


def environ(pid: int) -> dict[str, str]:
    raw = read_bytes(Path(f"/proc/{pid}/environ"))
    out: dict[str, str] = {}
    for part in raw.split(b"\0"):
        if not part or b"=" not in part:
            continue
        k, v = part.split(b"=", 1)
        out[k.decode("utf-8", "replace")] = v.decode("utf-8", "replace")
    return out


def ppid(pid: int) -> int | None:
    for line in read_text(Path(f"/proc/{pid}/status")).splitlines():
        if line.startswith("PPid:"):
            try:
                return int(line.split()[1])
            except Exception:
                return None
    return None


def start_time_ticks(pid: int) -> str:
    raw = read_text(Path(f"/proc/{pid}/stat"))
    try:
        after_comm = raw.rsplit(")", 1)[1].strip()
        fields = after_comm.split()
        return fields[19] if len(fields) > 19 else ""  # stat field 22
    except Exception:
        return ""


def comm(pid: int) -> str:
    return read_text(Path(f"/proc/{pid}/comm"))


def cwd(pid: int) -> str:
    try:
        return os.readlink(f"/proc/{pid}/cwd")
    except Exception:
        return ""


def elapsed(pid: int) -> int:
    try:
        out = subprocess.check_output(["ps", "-p", str(pid), "-o", "etimes="], text=True, timeout=2).strip()
        return int(out or "0")
    except Exception:
        return 0


def is_orphaned_to_init_or_systemd(pid: int) -> bool:
    parent = ppid(pid)
    if parent is None:
        return False
    if parent == 1:
        return True
    return comm(parent) == "systemd"


def is_workspace_cwd(path: str) -> bool:
    return bool(path) and any(path.startswith(prefix) for prefix in WORKSPACE_PREFIXES)


def is_stdin_or_eval_interpreter(argv: list[str]) -> bool:
    if not argv:
        return False
    base = os.path.basename(argv[0]).lower()
    args = argv[1:]
    if base.startswith("python"):
        return bool(args) and (args[0] == "-" or args[0] == "-c" or args[0].startswith("-c"))
    if base == "node" or base.startswith("nodejs"):
        return any(a == "-" or a == "-e" or a.startswith("--eval") or a.startswith("-e") for a in args[:3])
    if base in {"ruby", "perl", "php"}:
        return any(a == "-" or a == "-e" or a.startswith("-e") for a in args[:3])
    return False


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def notify_kill(pid: int, c: str, argv: list[str], reason: str, result: str) -> None:
    if not NOTIFY_CMD:
        return
    message = (
        "🛠️ OpenClaw exec watchdog 已终止高 CPU 孤儿进程\n"
        f"- PID: {pid}\n"
        f"- 工作目录: {c}\n"
        f"- 命令: {' '.join(argv) if argv else '(unknown)'}\n"
        f"- 原因: {reason}\n"
        f"- 处理结果: {result}\n"
        f"- 日志: {LOG_PATH}"
    )
    try:
        completed = subprocess.run(
            [NOTIFY_CMD, "--message", message],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=NOTIFY_TIMEOUT,
            check=False,
        )
        if completed.returncode == 0:
            log(f"notification sent pid={pid}")
        else:
            log(f"notification failed pid={pid} rc={completed.returncode} stdout={completed.stdout[-500:]!r} stderr={completed.stderr[-500:]!r}")
    except Exception as e:
        log(f"notification exception pid={pid}: {e}")


def terminate(pid: int, reason: str) -> None:
    argv = cmdline(pid)
    c = cwd(pid)
    age = elapsed(pid)
    log(f"MATCH pid={pid} elapsed={age}s cwd={c!r} argv={argv!r} reason={reason}")
    if DRY_RUN:
        log(f"DRY_RUN would terminate pid={pid}")
        return
    result = "unknown"
    try:
        os.kill(pid, signal.SIGTERM)
        result = "SIGTERM sent"
    except ProcessLookupError:
        result = "already exited before SIGTERM"
        log(f"pid={pid} {result}")
        notify_kill(pid, c, argv, reason, result)
        return
    except PermissionError as e:
        result = f"SIGTERM permission denied: {e}"
        log(f"pid={pid} {result}")
        notify_kill(pid, c, argv, reason, result)
        return
    deadline = time.time() + TERM_GRACE
    while time.time() < deadline:
        if not alive(pid):
            result = "exited after SIGTERM"
            log(f"pid={pid} {result}")
            notify_kill(pid, c, argv, reason, result)
            return
        time.sleep(0.2)
    if alive(pid):
        try:
            os.kill(pid, signal.SIGKILL)
            result = f"SIGKILL sent after {TERM_GRACE:.1f}s grace"
            log(f"pid={pid} {result}")
        except ProcessLookupError:
            result = "exited before SIGKILL"
            log(f"pid={pid} {result}")
        except PermissionError as e:
            result = f"SIGKILL permission denied: {e}"
            log(f"pid={pid} {result}")
    notify_kill(pid, c, argv, reason, result)


def candidate_pids() -> list[tuple[int, str, list[str], str]]:
    out: list[tuple[int, str, list[str], str]] = []
    uid = os.getuid()
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        if pid == os.getpid() or proc_uid(pid) != uid:
            continue
        env = environ(pid)
        if env.get("OPENCLAW_SHELL") != "exec":
            continue
        argv = cmdline(pid)
        if not is_stdin_or_eval_interpreter(argv):
            continue
        if not is_orphaned_to_init_or_systemd(pid):
            continue
        c = cwd(pid)
        if not is_workspace_cwd(c):
            continue
        stamp = start_time_ticks(pid)
        if not stamp:
            continue
        out.append((pid, c, argv, stamp))
    return out


def main() -> int:
    now = int(time.time())
    state = load_state()
    old_pids = state.get("pids") if isinstance(state.get("pids"), dict) else {}
    next_pids: dict[str, Any] = {}
    checked = first_high = risk_listed = escalated = matched = killed = cleared = 0

    for pid, c, argv, stamp in candidate_pids():
        checked += 1
        key = str(pid)
        cpu = measured_cpu(pid)
        if cpu is None:
            continue
        prev = old_pids.get(key) if isinstance(old_pids.get(key), dict) else None
        same_process = bool(prev and prev.get("start_time_ticks") == stamp)
        first_seen = int(prev.get("first_seen", now)) if same_process else now
        was_risky = same_process and bool(prev.get("risky"))
        log(f"sample pid={pid} cpu={cpu:.1f} threshold={MIN_CPU} risky={was_risky} first_seen={first_seen} cwd={c!r}")

        if cpu < MIN_CPU:
            if was_risky:
                cleared += 1
                log(f"clear-risk pid={pid} cpu={cpu:.1f} below threshold")
            continue

        first_high += 1
        if not was_risky and not THERMAL_TRIGGER:
            risk_listed += 1
            next_pids[key] = {
                "pid": pid,
                "start_time_ticks": stamp,
                "risky": True,
                "first_seen": now,
                "last_seen": now,
                "last_cpu": cpu,
                "cwd": c,
                "argv": argv,
            }
            log(f"risk-listed pid={pid} cpu={cpu:.1f}; will only escalate on a later timer run")
            continue

        if not THERMAL_TRIGGER and now - first_seen < RISK_MIN_AGE:
            next_pids[key] = {
                "pid": pid,
                "start_time_ticks": stamp,
                "risky": True,
                "first_seen": first_seen,
                "last_seen": now,
                "last_cpu": cpu,
                "cwd": c,
                "argv": argv,
            }
            log(f"risk-retained pid={pid} cpu={cpu:.1f}; risk age {now - first_seen}s < {RISK_MIN_AGE}s")
            continue

        escalated += 1
        samples = [cpu] + confirm_high_cpu(pid)
        if len(samples) >= CONFIRM_SAMPLES + 1 and all(sample >= MIN_CPU for sample in samples):
            matched += 1
            reason = f"openclaw-exec-orphan trigger={TRIGGER_REASON} thermal_trigger={THERMAL_TRIGGER} persisted_across_timer={was_risky} first_seen={first_seen} samples={','.join(f'{sample:.1f}' for sample in samples)} threshold={MIN_CPU}"
            terminate(pid, reason)
            killed += 1
        else:
            next_pids[key] = {
                "pid": pid,
                "start_time_ticks": stamp,
                "risky": True,
                "first_seen": first_seen,
                "last_seen": now,
                "last_cpu": samples[-1] if samples else cpu,
                "cwd": c,
                "argv": argv,
            }
            log(f"not-confirmed pid={pid} samples={','.join(f'{sample:.1f}' for sample in samples)}; retained on risk list")

    save_state({"updated_at": now, "min_cpu": MIN_CPU, "confirm_samples": CONFIRM_SAMPLES, "confirm_interval": CONFIRM_INTERVAL, "risk_min_age": RISK_MIN_AGE, "thermal_trigger": THERMAL_TRIGGER, "pids": next_pids})
    log(f"scan complete checked={checked} first_high={first_high} risk_listed={risk_listed} escalated={escalated} matched={matched} killed={killed} cleared={cleared} min_cpu={MIN_CPU} confirm_samples={CONFIRM_SAMPLES} confirm_interval={CONFIRM_INTERVAL}s thermal_trigger={THERMAL_TRIGGER} trigger_reason={TRIGGER_REASON} dry_run={DRY_RUN}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
