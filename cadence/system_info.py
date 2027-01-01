"""Non-root Linux system telemetry: hardware dossier, hwmon thermals, storage/SMART, and boot history."""

from __future__ import annotations

import os
import platform
import re
import shutil
import socket
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from .sensors import get_clock_pair

SYSFS_DMI = Path("/sys/class/dmi/id")
SYSFS_HWMON = Path("/sys/class/hwmon")
SYSFS_BLOCK = Path("/sys/block")
ACPI_PLATFORM_PROFILE = Path("/sys/firmware/acpi/platform_profile")


def _read_text(path: Path) -> str | None:
    try:
        val = path.read_text(encoding="utf-8", errors="replace").strip()
        return val or None
    except OSError:
        return None


def _read_int(path: Path) -> int | None:
    raw = _read_text(path)
    if raw is None:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def _run_cmd(args: list[str], timeout: float = 3.0) -> str | None:
    if not shutil.which(args[0]):
        return None
    try:
        proc = subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        if proc.returncode == 0:
            return proc.stdout
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def _read_os_release() -> dict[str, str]:
    out: dict[str, str] = {}
    for p in (Path("/etc/os-release"), Path("/usr/lib/os-release")):
        text = _read_text(p)
        if not text:
            continue
        for line in text.splitlines():
            if "=" not in line or line.startswith("#"):
                continue
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip().strip('"').strip("'")
        break
    return out


def _read_cpu_info() -> dict[str, Any]:
    model: str | None = None
    logical = os.cpu_count() or 1
    physical_ids: set[tuple[str, str]] = set()
    cur_phys = "0"
    text = _read_text(Path("/proc/cpuinfo"))
    if text:
        for line in text.splitlines():
            if line.startswith("model name") and model is None:
                model = line.split(":", 1)[1].strip()
            elif line.startswith("physical id"):
                cur_phys = line.split(":", 1)[1].strip()
            elif line.startswith("core id"):
                physical_ids.add((cur_phys, line.split(":", 1)[1].strip()))
    return {
        "model": model or platform.processor() or platform.machine(),
        "logical_cores": logical,
        "physical_cores": len(physical_ids) if physical_ids else None,
    }


def _read_gpu_info() -> list[str]:
    gpus: list[str] = []
    out = _run_cmd(["lspci"], timeout=2.0)
    if out:
        for line in out.splitlines():
            if re.search(r"\b(VGA compatible controller|3D controller|Display controller):", line, re.I):
                desc = line.split(":", 2)[-1].strip()
                desc = re.sub(r"\s*\(rev [0-9a-f]+\)\s*$", "", desc, flags=re.I)
                if desc and desc not in gpus:
                    gpus.append(desc)
    return gpus


def _read_mem_info() -> dict[str, float | None]:
    text = _read_text(Path("/proc/meminfo"))
    vals: dict[str, int] = {}
    if text:
        for line in text.splitlines():
            m = re.match(r"^(\w+):\s+(\d+)\s+kB", line)
            if m:
                vals[m.group(1)] = int(m.group(2))
    total_kb = vals.get("MemTotal")
    avail_kb = vals.get("MemAvailable")
    swap_total_kb = vals.get("SwapTotal")
    swap_free_kb = vals.get("SwapFree")

    mem_total_mb = round(total_kb / 1024.0, 1) if total_kb is not None else None
    mem_used_mb = (
        round((total_kb - avail_kb) / 1024.0, 1)
        if total_kb is not None and avail_kb is not None
        else None
    )
    swap_total_mb = round(swap_total_kb / 1024.0, 1) if swap_total_kb is not None else None
    swap_used_mb = (
        round((swap_total_kb - swap_free_kb) / 1024.0, 1)
        if swap_total_kb is not None and swap_free_kb is not None
        else None
    )
    return {
        "mem_total_mb": mem_total_mb,
        "mem_used_mb": mem_used_mb,
        "swap_total_mb": swap_total_mb,
        "swap_used_mb": swap_used_mb,
    }


def read_hwmon_sensors(base: Path = SYSFS_HWMON) -> dict[str, Any]:
    """Read CPU, NVMe, Wi-Fi temperatures (C) and fan RPM from /sys/class/hwmon."""
    cpu_temp_c: float | None = None
    cpu_fallback_c: float | None = None
    nvme_temp_c: float | None = None
    wifi_temp_c: float | None = None
    fan_rpm: int | None = None
    all_temps: list[dict[str, Any]] = []

    if not base.exists():
        return {
            "cpu_temp_c": None,
            "nvme_temp_c": None,
            "wifi_temp_c": None,
            "fan_rpm": None,
            "sensors": [],
        }

    for hw in sorted(base.iterdir(), key=lambda p: p.name):
        name = (_read_text(hw / "name") or "").lower()
        if not name:
            continue

        # Fans
        for f in sorted(hw.glob("fan*_input")):
            rpm = _read_int(f)
            if rpm is not None and rpm >= 0:
                if fan_rpm is None or rpm > fan_rpm:
                    fan_rpm = rpm

        # Temperatures
        for tf in sorted(hw.glob("temp*_input")):
            raw = _read_int(tf)
            if raw is None or raw <= -40000 or raw >= 150000:
                continue
            temp_c = round(raw / 1000.0, 1)
            prefix = tf.name.replace("_input", "")
            label = _read_text(hw / f"{prefix}_label") or prefix
            label_l = label.lower()

            if name in ("coretemp", "k10temp", "zenpower", "cpu_thermal", "x86_pkg_temp"):
                if "package" in label_l or "tctl" in label_l or "tdie" in label_l:
                    cpu_temp_c = temp_c
                elif cpu_temp_c is None:
                    cpu_temp_c = temp_c
                if "package" in label_l or "tctl" in label_l or "tdie" in label_l or prefix == "temp1":
                    all_temps.append({"chip": name, "label": label, "temp_c": temp_c})
            elif name == "acpitz":
                if cpu_fallback_c is None:
                    cpu_fallback_c = temp_c
            elif name == "nvme":
                if "composite" in label_l or nvme_temp_c is None:
                    nvme_temp_c = temp_c
                    all_temps.append({"chip": name, "label": label, "temp_c": temp_c})
            elif name.startswith("iwlwifi") or "wifi" in name:
                if wifi_temp_c is None:
                    wifi_temp_c = temp_c
                    all_temps.append({"chip": name, "label": "Wi-Fi", "temp_c": temp_c})

    if cpu_temp_c is None:
        cpu_temp_c = cpu_fallback_c

    return {
        "cpu_temp_c": cpu_temp_c,
        "nvme_temp_c": nvme_temp_c,
        "wifi_temp_c": wifi_temp_c,
        "fan_rpm": fan_rpm,
        "sensors": all_temps,
    }


def read_power_profile(path: Path = ACPI_PLATFORM_PROFILE) -> str | None:
    raw = _read_text(path)
    if not raw:
        return None
    return raw.strip()


def read_disk_mounts() -> list[dict[str, Any]]:
    """Read disk usage for / and separate /home mount (if distinct device)."""
    mounts: list[dict[str, Any]] = []
    seen_devs: set[int] = set()
    for mount_point in ("/", "/home"):
        try:
            st_dev = os.stat(mount_point).st_dev
            if st_dev in seen_devs:
                continue
            seen_devs.add(st_dev)
            sv = os.statvfs(mount_point)
            total_b = sv.f_blocks * sv.f_frsize
            free_b = sv.f_bavail * sv.f_frsize
            used_b = max(0, total_b - (sv.f_bfree * sv.f_frsize))
            if total_b <= 0:
                continue
            gb = 1024.0 ** 3
            mounts.append(
                {
                    "mount": mount_point,
                    "total_gb": round(total_b / gb, 1),
                    "used_gb": round(used_b / gb, 1),
                    "free_gb": round(free_b / gb, 1),
                    "used_pct": round((used_b / total_b) * 100.0, 1),
                }
            )
        except OSError:
            continue
    return mounts


def _parse_gvariant_number(text: str, key: str) -> int | None:
    m = re.search(
        rf"'{re.escape(key)}'\s*:\s*<(?:byte|uint16|uint32|uint64|int32|int64)\s+(0x[0-9a-fA-F]+|-?\d+)>",
        text,
    )
    if not m:
        return None
    raw = m.group(1)
    try:
        return int(raw, 16) if raw.startswith("0x") else int(raw)
    except ValueError:
        return None


def _parse_gvariant_string(text: str, key: str) -> str | None:
    m = re.search(rf"'{re.escape(key)}'\s*:\s*<'([^']*)'>", text)
    return m.group(1) if m else None


def read_udisks_nvme_smart() -> list[dict[str, Any]]:
    """Query UDisks2 over system D-Bus for non-root NVMe SMART health metrics."""
    intro = _run_cmd(
        [
            "gdbus",
            "call",
            "--system",
            "--dest",
            "org.freedesktop.UDisks2",
            "--object-path",
            "/org/freedesktop/UDisks2/drives",
            "--method",
            "org.freedesktop.DBus.Introspectable.Introspect",
        ],
        timeout=2.5,
    )
    if not intro:
        return []

    drive_nodes = re.findall(r'node name="([^"]+)"', intro)
    results: list[dict[str, Any]] = []

    for node in drive_nodes:
        obj_path = f"/org/freedesktop/UDisks2/drives/{node}"
        props = _run_cmd(
            [
                "gdbus",
                "call",
                "--system",
                "--dest",
                "org.freedesktop.UDisks2",
                "--object-path",
                obj_path,
                "--method",
                "org.freedesktop.DBus.Properties.GetAll",
                "org.freedesktop.UDisks2.NVMe.Controller",
            ],
            timeout=2.5,
        )
        if not props or "NVMeRevision" not in props:
            continue

        attrs = _run_cmd(
            [
                "gdbus",
                "call",
                "--system",
                "--dest",
                "org.freedesktop.UDisks2",
                "--object-path",
                obj_path,
                "--method",
                "org.freedesktop.UDisks2.NVMe.Controller.SmartGetAttributes",
                "{}",
            ],
            timeout=2.5,
        ) or ""

        temp_k = _parse_gvariant_number(props, "SmartTemperature")
        temp_c = round(temp_k - 273.15, 1) if temp_k and temp_k > 200 else None
        poh = _parse_gvariant_number(props, "SmartPowerOnHours")
        nvme_rev = _parse_gvariant_string(props, "NVMeRevision")
        selftest = _parse_gvariant_string(props, "SmartSelftestStatus")
        crit_empty = "'SmartCriticalWarning': <@as []>" in props

        wear_pct = _parse_gvariant_number(attrs, "percent_used")
        avail_spare = _parse_gvariant_number(attrs, "avail_spare")
        data_read_b = _parse_gvariant_number(attrs, "total_data_read")
        data_written_b = _parse_gvariant_number(attrs, "total_data_written")
        power_cycles = _parse_gvariant_number(attrs, "power_cycles")
        unsafe_shutdowns = _parse_gvariant_number(attrs, "unsafe_shutdowns")
        media_errors = _parse_gvariant_number(attrs, "media_errors")

        gb = 1000.0 ** 3
        results.append(
            {
                "id": node,
                "model": node.rsplit("_", 1)[0].replace("_", " "),
                "nvme_revision": nvme_rev,
                "selftest_status": selftest,
                "critical_warning": not crit_empty,
                "temperature_c": temp_c,
                "power_on_hours": poh,
                "wear_pct": wear_pct,
                "avail_spare_pct": avail_spare,
                "data_read_gb": round(data_read_b / gb, 1) if data_read_b is not None else None,
                "data_written_gb": round(data_written_b / gb, 1) if data_written_b is not None else None,
                "power_cycles": power_cycles,
                "unsafe_shutdowns": unsafe_shutdowns,
                "media_errors": media_errors,
            }
        )

    return results


def read_block_devices(base: Path = SYSFS_BLOCK) -> list[dict[str, Any]]:
    """Read physical block devices (nvme, sd, vd) from /sys/block."""
    devices: list[dict[str, Any]] = []
    if not base.exists():
        return devices
    for dev in sorted(base.iterdir(), key=lambda p: p.name):
        name = dev.name
        if name.startswith(("loop", "zram", "dm-", "sr", "ram")):
            continue
        sectors = _read_int(dev / "size")
        if not sectors or sectors <= 0:
            continue
        size_gb = round((sectors * 512) / (1000.0 ** 3), 1)
        model = _read_text(dev / "device" / "model")
        rotational = _read_int(dev / "queue" / "rotational")
        kind = "NVMe" if name.startswith("nvme") else ("HDD" if rotational == 1 else "SSD")
        devices.append(
            {
                "name": name,
                "model": model or name,
                "size_gb": size_gb,
                "kind": kind,
            }
        )
    return devices


def _parse_duration_token(val_str: str, unit: str) -> float:
    v = float(val_str)
    if unit == "ms":
        return v / 1000.0
    if unit == "min":
        return v * 60.0
    return v


def parse_systemd_analyze(output: str | None) -> dict[str, float] | None:
    """Parse `systemd-analyze` output into stage durations in seconds."""
    if not output:
        return None
    first_line = output.splitlines()[0] if output.splitlines() else ""
    if "Startup finished in" not in first_line:
        return None

    stages: dict[str, float] = {}
    for m in re.finditer(r"(\d+(?:\.\d+)?)(ms|s|min)\s*\((\w+)\)", first_line):
        stages[m.group(3).lower()] = round(_parse_duration_token(m.group(1), m.group(2)), 2)

    m_total = re.search(r"=\s*(?:(\d+)min\s+)?(\d+(?:\.\d+)?)(ms|s)", first_line)
    if m_total:
        mins = float(m_total.group(1) or 0)
        secs = _parse_duration_token(m_total.group(2), m_total.group(3))
        stages["total"] = round(mins * 60.0 + secs, 2)
    elif stages:
        stages["total"] = round(sum(stages.values()), 2)

    return stages or None


def read_boot_timing() -> dict[str, float] | None:
    out = _run_cmd(["systemd-analyze"], timeout=2.5)
    return parse_systemd_analyze(out)


def parse_journal_boots(output: str | None, limit: int = 12) -> list[dict[str, Any]]:
    """Parse `journalctl --list-boots --no-pager` into structured boot records."""
    if not output:
        return []
    boots: list[dict[str, Any]] = []
    # Example line:
    #  -1 bc17fe40b51a4d8e93014d85559d3458 Thu 2026-12-31 04:19:55 CET Fri 2027-01-01 15:26:05 CET
    line_re = re.compile(
        r"^\s*(-?\d+)\s+([0-9a-f]{32})\s+"
        r"[A-Za-z]{3}\s+(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})\s+\S+\s+"
        r"[A-Za-z]{3}\s+(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})\s+\S+"
    )
    for line in output.splitlines():
        m = line_re.match(line)
        if not m:
            continue
        offset = int(m.group(1))
        boot_id = m.group(2)
        try:
            start_dt = datetime.strptime(m.group(3), "%Y-%m-%d %H:%M:%S")
            end_dt = datetime.strptime(m.group(4), "%Y-%m-%d %H:%M:%S")
            start_ts = int(start_dt.timestamp())
            end_ts = int(end_dt.timestamp())
            dur_s = max(0, end_ts - start_ts)
        except ValueError:
            continue
        boots.append(
            {
                "offset": offset,
                "boot_id": boot_id[:8],
                "start_ts": start_ts,
                "end_ts": end_ts,
                "duration_s": dur_s,
                "current": offset == 0,
            }
        )
    boots.reverse()  # most recent first
    return boots[:limit]


def read_boot_history(limit: int = 12) -> list[dict[str, Any]]:
    out = _run_cmd(["journalctl", "--list-boots", "--no-pager"], timeout=3.0)
    return parse_journal_boots(out, limit=limit)


def read_smartctl_pkexec(device: str = "/dev/nvme0") -> dict[str, Any] | None:
    """On-demand SMART fallback via pkexec smartctl (interactive only, never used in background)."""
    if not shutil.which("pkexec") or not shutil.which("smartctl"):
        return None
    out = _run_cmd(["pkexec", "smartctl", "-j", "-a", device], timeout=30.0)
    if not out:
        return None
    import json

    try:
        return json.loads(out)
    except ValueError:
        return None


def read_hardware_info() -> dict[str, Any]:
    """Read static / slow-changing hardware and OS dossier."""
    os_rel = _read_os_release()
    cpu = _read_cpu_info()
    gpus = _read_gpu_info()
    mem = _read_mem_info()
    uname = os.uname()

    vendor = _read_text(SYSFS_DMI / "sys_vendor")
    product_ver = _read_text(SYSFS_DMI / "product_version")
    product_name = _read_text(SYSFS_DMI / "product_name")
    product_family = _read_text(SYSFS_DMI / "product_family")

    # Pick the most human-readable laptop model string
    model_candidates = [product_ver, product_family, product_name]
    device_model = next(
        (c for c in model_candidates if c and c.lower() not in ("none", "default string", "not specified")),
        product_name or "Linux Machine",
    )

    os_pretty = os_rel.get("PRETTY_NAME") or (
        f"{os_rel.get('NAME', 'Linux')} {os_rel.get('VERSION', '')}".strip()
    )

    return {
        "hostname": socket.gethostname(),
        "os_name": os_rel.get("NAME") or "Linux",
        "os_version": os_rel.get("VERSION") or os_pretty,
        "os_pretty": os_pretty,
        "kernel": uname.release,
        "arch": uname.machine,
        "vendor": vendor,
        "device_model": device_model,
        "product_code": product_name if product_name != device_model else None,
        "bios_version": _read_text(SYSFS_DMI / "bios_version"),
        "bios_date": _read_text(SYSFS_DMI / "bios_date"),
        "cpu_model": cpu["model"],
        "cpu_logical_cores": cpu["logical_cores"],
        "cpu_physical_cores": cpu["physical_cores"],
        "gpus": gpus,
        "mem_total_mb": mem["mem_total_mb"],
        "swap_total_mb": mem["swap_total_mb"],
        "drives": read_block_devices(),
        "nvme_smart": read_udisks_nvme_smart(),
        "mounts": read_disk_mounts(),
    }


def read_system_snapshot(hw_info: dict[str, Any] | None = None) -> dict[str, Any]:
    """Read a lightweight point-in-time system health snapshot for SQLite history."""
    now = int(time.time())
    hwmon = read_hwmon_sensors()
    mem = _read_mem_info()
    mounts = hw_info["mounts"] if hw_info and hw_info.get("mounts") else read_disk_mounts()
    nvme_list = hw_info["nvme_smart"] if hw_info and "nvme_smart" in hw_info else read_udisks_nvme_smart()
    bt, mono = get_clock_pair()

    root_mount = mounts[0] if mounts else {}
    primary_nvme = nvme_list[0] if nvme_list else {}

    try:
        load_15m = round(os.getloadavg()[2], 2)
    except OSError:
        load_15m = None

    os_rel = _read_os_release()
    os_ver = os_rel.get("PRETTY_NAME") or os_rel.get("VERSION")

    return {
        "ts": now,
        "cpu_temp_c": hwmon["cpu_temp_c"],
        "nvme_temp_c": hwmon["nvme_temp_c"] if hwmon["nvme_temp_c"] is not None else primary_nvme.get("temperature_c"),
        "wifi_temp_c": hwmon["wifi_temp_c"],
        "fan_rpm": hwmon["fan_rpm"],
        "power_profile": read_power_profile(),
        "mem_used_mb": mem["mem_used_mb"],
        "mem_total_mb": mem["mem_total_mb"],
        "disk_used_gb": root_mount.get("used_gb"),
        "disk_total_gb": root_mount.get("total_gb"),
        "disk_pct": root_mount.get("used_pct"),
        "nvme_wear_pct": primary_nvme.get("wear_pct"),
        "nvme_tbw_gb": primary_nvme.get("data_written_gb"),
        "nvme_power_on_hours": primary_nvme.get("power_on_hours"),
        "load_avg_15m": load_15m,
        "uptime_s": round(bt, 1),
        "awake_uptime_s": round(mono, 1),
        "kernel_version": os.uname().release,
        "bios_version": _read_text(SYSFS_DMI / "bios_version"),
        "os_version": os_ver,
    }
