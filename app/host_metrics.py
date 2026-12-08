"""Native Linux host metrics reader (replaces the Node Exporter sidecar)."""
import os
import re
import socket
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

HOST_PROC = Path(os.getenv("HOST_PROC", "/host/proc"))
HOST_SYS = Path(os.getenv("HOST_SYS", "/host/sys"))
HOST_ROOT = Path(os.getenv("HOST_ROOT", "/host"))
_lock = threading.Lock()
_previous = {"cpu": None, "network": None, "at": None}


def _read(path, default=""):
    try:
        return Path(path).read_text(errors="replace")
    except (OSError, ValueError):
        return default


def _cpu_counters():
    line = next((line for line in _read(HOST_PROC / "stat").splitlines()
                 if line.startswith("cpu ")), "")
    values = [int(value) for value in line.split()[1:]]
    if len(values) < 4:
        raise ValueError("Host CPU counters are unavailable")
    total = sum(values)
    idle = values[3] + (values[4] if len(values) > 4 else 0)
    return total, idle


def _network_counters():
    rx = tx = 0
    for line in _read(HOST_PROC / "net/dev").splitlines()[2:]:
        if ":" not in line:
            continue
        device, values = line.split(":", 1)
        if device.strip() == "lo":
            continue
        fields = values.split()
        if len(fields) >= 9:
            rx += int(fields[0])
            tx += int(fields[8])
    return rx, tx


def _meminfo():
    values = {}
    for line in _read(HOST_PROC / "meminfo").splitlines():
        match = re.match(r"^(\w+):\s+(\d+)", line)
        if match:
            values[match.group(1)] = int(match.group(2)) * 1024
    return values


def _disk_usage():
    disks = []
    ignored = {"tmpfs", "devtmpfs", "overlay", "squashfs", "proc", "sysfs", "cgroup",
               "cgroup2", "devpts", "securityfs", "debugfs", "tracefs", "fusectl",
               "mqueue", "hugetlbfs", "nsfs", "autofs"}
    seen = set()
    for line in _read(HOST_PROC / "1/mountinfo").splitlines():
        fields = line.split()
        try:
            separator = fields.index("-")
            mount = fields[4].replace("\\040", " ").replace("\\011", "\t")
            fstype = fields[separator + 1]
            device = fields[separator + 2]
            if mount in seen or fstype in ignored or mount.startswith(("/proc", "/sys", "/dev", "/run")):
                continue
            seen.add(mount)
            host_path = HOST_ROOT / mount.lstrip("/")
            stats = os.statvfs(host_path)
            total = stats.f_blocks * stats.f_frsize
            available = stats.f_bavail * stats.f_frsize
            if total <= 0:
                continue
            used = max(0, total - available)
            disks.append({
                "mount": mount, "device": device, "fstype": fstype,
                "total_bytes": int(total), "used_bytes": int(used),
                "used_percent": round(min(100.0, used / total * 100.0), 1),
            })
        except (ValueError, IndexError, OSError):
            continue
    disks.sort(key=lambda item: (item["mount"] != "/", item["mount"]))
    return disks[:12]


def _temperatures():
    values = []
    base = HOST_SYS / "class/hwmon"
    try:
        sensors = base.glob("hwmon*/temp*_input")
        for path in sensors:
            chip = _read(path.parent / "name").strip().lower()
            if not any(name in chip for name in ("coretemp", "nvme")):
                continue
            try:
                value = float(path.read_text().strip()) / 1000.0
                if -20 <= value <= 150:
                    values.append(round(value, 1))
            except (OSError, ValueError):
                continue
    except OSError:
        pass
    return values


def get_host_metrics():
    cpu_total, cpu_idle = _cpu_counters()
    network_rx, network_tx = _network_counters()
    now = time.monotonic()
    cpu_percent = rx_rate = tx_rate = 0.0
    with _lock:
        previous = _previous
        if previous["cpu"] is not None and previous["at"] is not None:
            elapsed = max(0.001, now - previous["at"])
            total_delta = cpu_total - previous["cpu"][0]
            idle_delta = cpu_idle - previous["cpu"][1]
            if total_delta > 0:
                cpu_percent = max(0.0, min(100.0, (1.0 - idle_delta / total_delta) * 100.0))
            if previous["network"] is not None:
                rx_rate = max(0.0, (network_rx - previous["network"][0]) / elapsed)
                tx_rate = max(0.0, (network_tx - previous["network"][1]) / elapsed)
        _previous.update({"cpu": (cpu_total, cpu_idle), "network": (network_rx, network_tx), "at": now})

    memory = _meminfo()
    memory_total = memory.get("MemTotal", 0)
    memory_available = memory.get("MemAvailable", memory.get("MemFree", 0))
    swap_total = memory.get("SwapTotal", 0)
    swap_free = memory.get("SwapFree", 0)
    uptime_text = _read(HOST_PROC / "uptime", "0").split()
    load_values = _read(HOST_PROC / "loadavg", "0 0 0").split()
    hostname = _read(HOST_ROOT / "etc/hostname").strip()
    if not hostname:
        hostname = _read(HOST_PROC / "sys/kernel/hostname", socket.gethostname()).strip()
    try:
        uptime = max(0.0, float(uptime_text[0]))
    except (ValueError, IndexError):
        uptime = 0.0
    try:
        load = [round(float(value), 2) for value in load_values[:3]]
    except ValueError:
        load = [0.0, 0.0, 0.0]

    return {
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "hostname": hostname or socket.gethostname(),
        "cpu_percent": round(cpu_percent, 1),
        "memory": {"total_bytes": int(memory_total),
                   "used_bytes": int(max(0, memory_total - memory_available)),
                   "available_bytes": int(memory_available),
                   "used_percent": round(max(0.0, memory_total - memory_available) / memory_total * 100.0, 1) if memory_total else 0.0},
        "swap": {"total_bytes": int(swap_total),
                 "used_bytes": int(max(0, swap_total - swap_free)),
                 "used_percent": round(max(0, swap_total - swap_free) / swap_total * 100.0, 1) if swap_total else 0.0},
        "uptime_seconds": int(uptime),
        "load_average": load,
        "network": {"rx_bytes_per_second": round(rx_rate, 1), "tx_bytes_per_second": round(tx_rate, 1)},
        "temperatures_celsius": _temperatures(),
        "disks": _disk_usage(),
    }
