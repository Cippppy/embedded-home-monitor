"""Raspberry Pi 5 fan (official Active Cooler or a case fan on the FAN header), via sysfs.

Normally the kernel sets the fan speed from the CPU temperature. For a manual speed we
pause the kernel's thermal governor (so it stops overriding us) and set the fan's cooling
level ourselves. "Auto" hands control back to the kernel.
"""
from pathlib import Path

THERMAL = Path("/sys/class/thermal")
HWMON = Path("/sys/class/hwmon")
ZONE = THERMAL / "thermal_zone0"
# What the kernel was doing when we took over, so "Auto" can hand back a matching state.
SAVED = Path("/tmp/pi-fan-saved")
LEVEL_NAMES = ["Off", "Low", "Medium", "High", "Max"]


class FanError(Exception):
    pass


def _read(path):
    try:
        return path.read_text().strip()
    except OSError:
        return None


def _write(path, value):
    try:
        path.write_text(f"{value}\n")
    except PermissionError:
        raise FanError(
            f"No permission to write {path}. Install 99-pi-fan.rules (see the setup notes)."
        ) from None
    except OSError as e:
        raise FanError(f"Couldn't write {path}: {e.strerror}") from None


def _cooling_device():
    for t in THERMAL.glob("cooling_device*/type"):
        if _read(t) == "pwm-fan":
            return t.parent
    return None


def _hwmon():
    for n in HWMON.glob("hwmon*/name"):
        if _read(n) == "pwmfan":
            return n.parent
    return None


def _manual_switch():
    """(file, manual value, default auto value) used to pause the kernel's fan control.

    Prefer the user_space governor (keeps critical-temperature shutdown working);
    fall back to disabling the thermal zone if the kernel doesn't have it.
    """
    if "user_space" in (_read(ZONE / "available_policies") or "").split():
        return ZONE / "policy", "user_space", "step_wise"
    return ZONE / "mode", "disabled", "enabled"


def available():
    return _cooling_device() is not None


def levels():
    """Names of the fan's speed levels, slowest first."""
    top = int(_read(_cooling_device() / "max_state") or 0)
    return LEVEL_NAMES if top == 4 else [f"Level {i}" for i in range(top + 1)]


def level():
    return int(_read(_cooling_device() / "cur_state") or 0)


def rpm():
    h = _hwmon()
    v = _read(h / "fan1_input") if h else None
    return int(v) if v else None


def power_pct():
    h = _hwmon()
    v = _read(h / "pwm1") if h else None
    return round(int(v) * 100 / 255) if v else None


def is_auto():
    path, manual, _ = _manual_switch()
    return _read(path) != manual


def set_level(n):
    """Run the fan at a fixed level (0 = off) until set_auto() is called or the Pi reboots."""
    cdev = _cooling_device()
    if cdev is None:
        raise FanError("No controllable fan found.")
    path, manual, _ = _manual_switch()
    if is_auto():
        SAVED.write_text(f"{_read(path)} {level()}")
        _write(path, manual)
    _write(cdev / "cur_state", n)


def set_auto():
    """Give fan control back to the kernel."""
    cdev = _cooling_device()
    path, _, default_auto = _manual_switch()
    if cdev is None or is_auto():
        return
    saved = (_read(SAVED) or "").split()
    if len(saved) == 2:
        # Put the fan back at the level the kernel last chose; it only changes the level
        # when the temperature crosses a threshold, so otherwise our manual level would stick.
        _write(cdev / "cur_state", saved[1])
    _write(path, saved[0] if saved else default_auto)
    SAVED.unlink(missing_ok=True)