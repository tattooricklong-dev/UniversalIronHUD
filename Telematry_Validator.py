#!/usr/bin/env python3
"""MODULE: telemetry_arbiter_v2.py | HOST: FRNTLCORTEX | DOC: TECH-SPEC-2026-1013-SYS-REV2"""

import ctypes
from ctypes import wintypes
import datetime
import json
import os
import subprocess
import sys
import time
from typing import Dict, List, Optional, Tuple, TypedDict
import zlib

EXIT_SUCCESS = 0
EXIT_VALIDATION_FAILURE = 1
EXIT_TRANSFORM_ERROR = 2
EXIT_RESOURCE_LIMIT = 3
EXIT_INTERRUPTED = 130


class MemoryTelemetry(TypedDict):
    ram_total_mb: float
    ram_avail_mb: float
    ram_used_mb: float
    commit_total_mb: float
    commit_avail_mb: float
    commit_used_mb: float
    disk_pagefile_margin_mb: float


class VolumeTelemetry(TypedDict):
    drive: str
    online: bool
    io_latency_ms: float
    total_gb: Optional[float]
    free_gb: Optional[float]
    winerror: Optional[int]


class GpuTelemetry(TypedDict):
    available: bool
    name: Optional[str]
    pstate: Optional[str]
    pcie_gen: Optional[str]
    util_pct: Optional[float]
    power_w: Optional[float]
    temp_c: Optional[int]
    vram_used_mb: Optional[float]
    vram_total_mb: Optional[float]
    clock_mhz: Optional[int]
    error: Optional[str]


class PayloadContract(TypedDict):
    timestamp_utc: str
    host: str
    cpu_percent_500ms_delta: float
    memory: MemoryTelemetry
    volumes: Dict[str, VolumeTelemetry]
    gpu: GpuTelemetry


class EnvelopeContract(TypedDict):
    crc32: str
    payload: PayloadContract


class FILETIME(ctypes.Structure):
    _fields_ = [
        ("dwLowDateTime", wintypes.DWORD),
        ("dwHighDateTime", wintypes.DWORD),
    ]


class MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", wintypes.DWORD),
        ("dwMemoryLoad", wintypes.DWORD),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


def ft_int(ft: FILETIME) -> int:
    return (ft.dwHighDateTime << 32) | ft.dwLowDateTime


def poll_cpu(window: float = 0.5) -> float:
    i1, k1, u1 = FILETIME(), FILETIME(), FILETIME()
    i2, k2, u2 = FILETIME(), FILETIME(), FILETIME()

    if not ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(i1), ctypes.byref(k1), ctypes.byref(u1)):
        return 0.0

    time.sleep(window)

    if not ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(i2), ctypes.byref(k2), ctypes.byref(u2)):
        return 0.0

    idle_delta = ft_int(i2) - ft_int(i1)
    kernel_delta = ft_int(k2) - ft_int(k1)
    user_delta = ft_int(u2) - ft_int(u1)
    total_time = kernel_delta + user_delta

    if total_time <= 0:
        return 0.0

    load = ((total_time - idle_delta) / float(total_time)) * 100.0
    return round(max(0.0, min(100.0, load)), 2)


def poll_mem() -> MemoryTelemetry:
    m = MEMORYSTATUSEX()
    m.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
        return {
            "ram_total_mb": 0.0,
            "ram_avail_mb": 0.0,
            "ram_used_mb": 0.0,
            "commit_total_mb": 0.0,
            "commit_avail_mb": 0.0,
            "commit_used_mb": 0.0,
            "disk_pagefile_margin_mb": 0.0,
        }

    mb = 1048576.0
    rt, ra = round(m.ullTotalPhys / mb, 1), round(m.ullAvailPhys / mb, 1)
    ct, ca = round(m.ullTotalPageFile / mb, 1), round(m.ullAvailPageFile / mb, 1)

    return {
        "ram_total_mb": rt,
        "ram_avail_mb": ra,
        "ram_used_mb": round(rt - ra, 1),
        "commit_total_mb": ct,
        "commit_avail_mb": ca,
        "commit_used_mb": round(ct - ca, 1),
        "disk_pagefile_margin_mb": round(max(0.0, ct - rt), 1),
    }


def poll_vol(root: str) -> VolumeTelemetry:
    fc = ctypes.c_ulonglong(0)
    tb = ctypes.c_ulonglong(0)
    tf = ctypes.c_ulonglong(0)

    t0 = time.perf_counter_ns()
    ok = ctypes.windll.kernel32.GetDiskFreeSpaceExW(
        ctypes.c_wchar_p(root), ctypes.byref(fc), ctypes.byref(tb), ctypes.byref(tf)
    )
    lat = round((time.perf_counter_ns() - t0) / 1e6, 3)

    if not ok:
        return {
            "drive": root,
            "online": False,
            "winerror": int(ctypes.GetLastError()),
            "io_latency_ms": lat,
            "total_gb": None,
            "free_gb": None,
        }

    gb = float(1024**3)
    return {
        "drive": root,
        "online": True,
        "io_latency_ms": lat,
        "total_gb": round(tb.value / gb, 2),
        "free_gb": round(tf.value / gb, 2),
        "winerror": None,
    }


def poll_gpu() -> GpuTelemetry:
    cmd = [
        "nvidia-smi",
        "--query-gpu=name,pstate,pcie.link.gen.current,utilization.gpu,power.draw,temperature.gpu,memory.used,memory.total,clocks.current.graphics",
        "--format=csv,noheader,nounits",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=10, check=True)
        lines = [line.strip() for line in proc.stdout.strip().splitlines() if line.strip()]
        if not lines:
            return _empty_gpu_telemetry("Empty response from nvidia-smi")

        fields = [x.strip() for x in lines[0].split(",")]
        if len(fields) != 9:
            return _empty_gpu_telemetry(f"Invalid field count: expected 9, received {len(fields)}")

        return {
            "available": True,
            "name": fields[0],
            "pstate": fields[1],
            "pcie_gen": fields[2],
            "util_pct": float(fields[3]),
            "power_w": float(fields[4]),
            "temp_c": int(float(fields[5])),
            "vram_used_mb": float(fields[6]),
            "vram_total_mb": float(fields[7]),
            "clock_mhz": int(float(fields[8])),
            "error": None,
        }
    except (subprocess.SubprocessError, FileNotFoundError, ValueError, OSError) as e:
        return _empty_gpu_telemetry(f"{type(e).__name__}: {str(e)}")


def _empty_gpu_telemetry(err_msg: str) -> GpuTelemetry:
    return {
        "available": False,
        "name": None,
        "pstate": None,
        "pcie_gen": None,
        "util_pct": None,
        "power_w": None,
        "temp_c": None,
        "vram_used_mb": None,
        "vram_total_mb": None,
        "clock_mhz": None,
        "error": err_msg,
    }


def main() -> int:
    try:
        payload: PayloadContract = {
            "timestamp_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "host": "FRNTLCORTEX",
            "cpu_percent_500ms_delta": poll_cpu(0.5),
            "memory": poll_mem(),
            "volumes": {"C": poll_vol("C:\\"), "B": poll_vol("B:\\")},
            "gpu": poll_gpu(),
        }

        serialized_payload = json.dumps(payload, sort_keys=True).encode("utf-8")
        crc = f"{zlib.crc32(serialized_payload) & 0xFFFFFFFF:08x}"
        envelope: EnvelopeContract = {"crc32": crc, "payload": payload}
        env_json = json.dumps(envelope, indent=2)

        storage_targets = [
            os.path.join(r"B:\SysArbiterTelemetry", "arbiter_state_ledger.json"),
            os.path.join(r"C:\ProgramData\SysArbiterFallback", "arbiter_state_ledger.json"),
        ]

        sink_failures: List[Tuple[str, str]] = []
        for target in storage_targets:
            try:
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with open(target, "w", encoding="utf-8") as f:
                    f.write(env_json)
            except OSError as ex:
                sink_failures.append((target, str(ex)))

        if len(sink_failures) == len(storage_targets):
            for path, err in sink_failures:
                sys.stderr.write(f"CRITICAL: Failed write to {path} - {err}\n")
            return EXIT_RESOURCE_LIMIT

        sys.stdout.write(env_json + "\n")
        return EXIT_SUCCESS

    except KeyboardInterrupt:
        return EXIT_INTERRUPTED
    except Exception as ex:
        sys.stderr.write(f"FATAL: Unhandled failure in main loop - {type(ex).__name__}: {str(ex)}\n")
        return EXIT_TRANSFORM_ERROR


if __name__ == "__main__":
    sys.exit(main())