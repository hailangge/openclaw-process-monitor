#!/usr/bin/env python3
"""Temperature-gated trigger for OpenClaw exec watchdog.

Unified two-stage thermal policy:
1. Poll or kernel thermal event reads temperature only.
2. First over-threshold observation records a thermal risk entry; no process scan.
3. A later observation at least RISK_MIN_AGE seconds later that is still over threshold
   triggers openclaw-exec-watchdog in thermal-trigger mode.
4. The exec watchdog then looks only for narrow OpenClaw exec orphan candidates and
   requires short high-CPU confirmation samples before killing.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

THRESHOLD_C = float(os.environ.get("OPENCLAW_THERMAL_WATCHDOG_THRESHOLD_C", "85"))
RISK_MIN_AGE = float(os.environ.get("OPENCLAW_THERMAL_WATCHDOG_RISK_MIN_AGE", "900"))  # 15 minutes
DEFAULT_BASE_DIR = Path(os.environ.get("OPENCLAW_PROCESS_MONITOR_HOME", str(Path.home() / ".openclaw")))
DEFAULT_INSTALL_ROOT = Path(os.environ.get("OPENCLAW_PROCESS_MONITOR_INSTALL_ROOT", str(Path(__file__).resolve().parent.parent)))
STATE_PATH = Path(os.environ.get("OPENCLAW_THERMAL_WATCHDOG_STATE", str(DEFAULT_BASE_DIR / "state" / "openclaw-thermal-watchdog.json")))
LOG_PATH = Path(os.environ.get("OPENCLAW_THERMAL_WATCHDOG_LOG", str(DEFAULT_BASE_DIR / "logs" / "openclaw-thermal-watchdog.log")))
EXEC_WATCHDOG = os.environ.get("OPENCLAW_EXEC_WATCHDOG", str(DEFAULT_INSTALL_ROOT / "scripts" / "openclaw-exec-watchdog.py"))
TRIGGER_SOURCE = os.environ.get("OPENCLAW_THERMAL_WATCHDOG_TRIGGER_SOURCE", "timer")
TRIGGER_DETAIL = os.environ.get("OPENCLAW_THERMAL_WATCHDOG_TRIGGER_DETAIL", "")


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


def load_state() -> dict[str, Any]:
    try:
        text = STATE_PATH.read_text(encoding="utf-8").strip()
        data = json.loads(text)
        return data if isinstance(data, dict) else {}
    except Exception:
        # Older version stored a bare timestamp; ignore it.
        return {}


def save_state(state: dict[str, Any]) -> None:
    try:
        STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = STATE_PATH.with_suffix(STATE_PATH.suffix + ".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
        tmp.replace(STATE_PATH)
    except Exception as e:
        log(f"state-write-failed: {e}")


def read_float(path: Path) -> float | None:
    try:
        return float(path.read_text().strip()) / 1000.0
    except Exception:
        return None


def discover_temp_paths() -> list[tuple[str, Path]]:
    paths: list[tuple[str, Path]] = []
    for h in sorted(Path("/sys/class/hwmon").glob("hwmon*")):
        try:
            name = (h / "name").read_text(errors="replace").strip()
        except Exception:
            name = ""
        for inp in sorted(h.glob("temp*_input")):
            label_path = inp.with_name(inp.name.replace("_input", "_label"))
            try:
                label = label_path.read_text(errors="replace").strip() if label_path.exists() else inp.stem
            except Exception:
                label = inp.stem
            if name == "coretemp" and ("Package" in label or label == "temp1"):
                paths.append((f"hwmon:{name}:{label}", inp))
    for z in sorted(Path("/sys/class/thermal").glob("thermal_zone*")):
        try:
            typ = (z / "type").read_text(errors="replace").strip()
        except Exception:
            typ = ""
        if typ in {"x86_pkg_temp", "acpitz"}:
            paths.append((f"thermal:{typ}:{z.name}", z / "temp"))
    return paths


def current_temperature() -> tuple[float | None, str, list[str]]:
    readings: list[tuple[float, str]] = []
    errors: list[str] = []
    for label, path in discover_temp_paths():
        value = read_float(path)
        if value is None:
            errors.append(f"{label}=unreadable")
            continue
        if value < 0 or value > 150:
            errors.append(f"{label}=ignored({value:.1f}C)")
            continue
        readings.append((value, label))
    if not readings:
        return None, "none", errors
    value, label = max(readings, key=lambda x: x[0])
    detail = ", ".join(f"{lbl}:{val:.1f}C" for val, lbl in sorted(readings, reverse=True))
    return value, f"{label} max={value:.1f}C [{detail}]", errors


def run_exec_watchdog(temp_c: float, detail: str, first_seen: int) -> int:
    env = os.environ.copy()
    env["OPENCLAW_EXEC_WATCHDOG_THERMAL_TRIGGER"] = "1"
    env["OPENCLAW_EXEC_WATCHDOG_TRIGGER_REASON"] = (
        f"thermal-confirmed:source={TRIGGER_SOURCE}:temp={temp_c:.1f}C:"
        f"first_seen={first_seen}:risk_age={int(time.time()) - first_seen}s:{detail}"
    )
    proc = subprocess.run([sys.executable, EXEC_WATCHDOG], env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=180)
    if proc.stdout:
        for line in proc.stdout.splitlines():
            log(f"exec-watchdog stdout: {line}")
    if proc.stderr:
        for line in proc.stderr.splitlines():
            log(f"exec-watchdog stderr: {line}")
    return proc.returncode


def main() -> int:
    now = int(time.time())
    temp_c, detail, errors = current_temperature()
    if temp_c is None:
        log(f"no valid temperature readings source={TRIGGER_SOURCE} errors={errors}")
        return 0

    state = load_state()
    risk = state.get("risk") if isinstance(state.get("risk"), dict) else None
    log(f"temperature sample source={TRIGGER_SOURCE} temp={temp_c:.1f}C threshold={THRESHOLD_C:.1f}C detail={detail}")

    if temp_c < THRESHOLD_C:
        if risk:
            log(f"clear thermal risk: temp={temp_c:.1f}C below threshold; previous_first_seen={risk.get('first_seen')}")
        save_state({"updated_at": now, "threshold_c": THRESHOLD_C, "risk": None})
        return 0

    if not risk:
        save_state({
            "updated_at": now,
            "threshold_c": THRESHOLD_C,
            "risk_min_age": RISK_MIN_AGE,
            "risk": {
                "first_seen": now,
                "last_seen": now,
                "first_temp_c": temp_c,
                "last_temp_c": temp_c,
                "first_detail": detail,
                "last_detail": detail,
                "source": TRIGGER_SOURCE,
                "trigger_detail": TRIGGER_DETAIL,
            },
        })
        log(f"thermal-risk-listed temp={temp_c:.1f}C; wait for later sample >= {RISK_MIN_AGE:.0f}s")
        return 0

    first_seen = int(risk.get("first_seen", now))
    risk_age = now - first_seen
    if risk_age < RISK_MIN_AGE:
        risk.update({"last_seen": now, "last_temp_c": temp_c, "last_detail": detail, "source": TRIGGER_SOURCE, "trigger_detail": TRIGGER_DETAIL})
        save_state({"updated_at": now, "threshold_c": THRESHOLD_C, "risk_min_age": RISK_MIN_AGE, "risk": risk})
        log(f"thermal-risk-retained temp={temp_c:.1f}C risk_age={risk_age}s < {RISK_MIN_AGE:.0f}s")
        return 0

    log(f"thermal-risk-confirmed temp={temp_c:.1f}C risk_age={risk_age}s; invoking exec watchdog")
    rc = run_exec_watchdog(temp_c, detail, first_seen)
    save_state({
        "updated_at": now,
        "threshold_c": THRESHOLD_C,
        "risk_min_age": RISK_MIN_AGE,
        "risk": {
            "first_seen": first_seen,
            "last_seen": now,
            "first_temp_c": risk.get("first_temp_c", temp_c),
            "last_temp_c": temp_c,
            "first_detail": risk.get("first_detail", detail),
            "last_detail": detail,
            "source": TRIGGER_SOURCE,
            "trigger_detail": TRIGGER_DETAIL,
            "last_exec_watchdog_rc": rc,
        },
    })
    log(f"thermal-trigger exec-watchdog rc={rc}")
    return 0 if rc == 0 else rc


if __name__ == "__main__":
    raise SystemExit(main())
