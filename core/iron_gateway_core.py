"""
iron_gateway_core.py - Bare-Metal Telemetry Collector & Triad Consensus
Zero third-party dependencies. Python 3.10+ standard library.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import time
import threading
from typing import Dict, Any, Tuple, Optional, List

from core.nvml_probe import NVMLDriverProbe

# --- Win32 Struct Definitions ---

class MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", wintypes.DWORD),
        ("dwMemoryLoad", wintypes.DWORD),
        ("ullTotalPhys", ctypes.c_uint64),
        ("ullAvailPhys", ctypes.c_uint64),
        ("ullTotalPageFile", ctypes.c_uint64),
        ("ullAvailPageFile", ctypes.c_uint64),
        ("ullTotalVirtual", ctypes.c_uint64),
        ("ullAvailVirtual", ctypes.c_uint64),
        ("ullAvailExtendedVirtual", ctypes.c_uint64),
    ]

class PROCESSENTRY32(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.POINTER(wintypes.ULONG)),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", ctypes.c_char * 260),
    ]

class PROCESS_MEMORY_COUNTERS_EX(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("PageFaultCount", wintypes.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
        ("PrivateUsage", ctypes.c_size_t),
    ]

class IO_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_uint64),
        ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64),
        ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64),
        ("OtherTransferCount", ctypes.c_uint64),
    ]

# --- Low-Level Probe Implementations ---

def read_system_memory() -> Dict[str, float]:
    stat = MEMORYSTATUSEX()
    stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
        return {"ram_pct": 0.0, "ram_used_mb": 0.0, "ram_total_mb": 0.0, "pf_used_mb": 0.0}

    total_phys = stat.ullTotalPhys / (1024 * 1024)
    avail_phys = stat.ullAvailPhys / (1024 * 1024)
    total_pf = stat.ullTotalPageFile / (1024 * 1024)
    avail_pf = stat.ullAvailPageFile / (1024 * 1024)

    return {
        "ram_pct": float(stat.dwMemoryLoad),
        "ram_used_mb": round(total_phys - avail_phys, 1),
        "ram_total_mb": round(total_phys, 1),
        "pf_used_mb": round(total_pf - avail_pf, 1),
        "pf_total_mb": round(total_pf, 1),
    }

def read_system_cpu_times() -> Tuple[int, int, int]:
    idle = ctypes.c_uint64()
    kernel = ctypes.c_uint64()
    user = ctypes.c_uint64()
    if not ctypes.windll.kernel32.GetSystemTimes(
        ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)
    ):
        return (0, 0, 0)
    return (idle.value, kernel.value, user.value)

def inspect_targeted_process(target: str) -> Dict[str, Any]:
    """
    Scans process snapshots, resolving access control limitations gracefully.
    Handles ERROR_ACCESS_DENIED (5) and dead-PID truncation.
    """
    TH32CS_SNAPPROCESS = 0x00000002
    h_snap = ctypes.windll.kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if h_snap == -1:
        return {"found": False, "error": "SNAPSHOT_FAILED"}

    pe = PROCESSENTRY32()
    pe.dwSize = ctypes.sizeof(PROCESSENTRY32)
    matched_pids: List[Tuple[int, str]] = []

    is_pid = target.isdigit()
    target_pid = int(target) if is_pid else None
    target_name = target.lower().encode("utf-8")

    success = ctypes.windll.kernel32.Process32First(h_snap, ctypes.byref(pe))
    while success:
        current_pid = pe.th32ProcessID
        current_name = pe.szExeFile
        if is_pid and current_pid == target_pid:
            matched_pids.append((current_pid, current_name.decode("utf-8", "ignore")))
            break
        elif not is_pid and target_name in current_name.lower():
            matched_pids.append((current_pid, current_name.decode("utf-8", "ignore")))
        success = ctypes.windll.kernel32.Process32Next(h_snap, ctypes.byref(pe))

    ctypes.windll.kernel32.CloseHandle(h_snap)

    if not matched_pids:
        return {"found": False, "target": target}

    total_ws = 0
    total_private = 0
    read_bytes = 0
    write_bytes = 0
    accessible_instances = 0

    # Query Limited Info avoids requiring elevated SeDebugPrivilege
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    PROCESS_VM_READ = 0x0010

    for pid, _ in matched_pids:
        # Tiered access strategy: Attempt VM_READ first, fall back to LIMITED_INFORMATION
        h_proc = ctypes.windll.kernel32.OpenProcess(
            PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_VM_READ, False, pid
        )
        if not h_proc:
            h_proc = ctypes.windll.kernel32.OpenProcess(
                PROCESS_QUERY_LIMITED_INFORMATION, False, pid
            )

        if not h_proc:
            continue

        pmc = PROCESS_MEMORY_COUNTERS_EX()
        pmc.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS_EX)
        if ctypes.windll.psapi.GetProcessMemoryInfo(h_proc, ctypes.byref(pmc), pmc.cb):
            total_ws += pmc.WorkingSetSize
            total_private += pmc.PrivateUsage

        io = IO_COUNTERS()
        if ctypes.windll.kernel32.GetProcessIoCounters(h_proc, ctypes.byref(io)):
            read_bytes += io.ReadTransferCount
            write_bytes += io.WriteTransferCount

        ctypes.windll.kernel32.CloseHandle(h_proc)
        accessible_instances += 1

    return {
        "found": True,
        "target": target,
        "matched_instances": len(matched_pids),
        "accessible_instances": accessible_instances,
        "primary_pid": matched_pids[0][0],
        "exe_name": matched_pids[0][1],
        "working_set_mb": round(total_ws / (1024 * 1024), 2),
        "private_bytes_mb": round(total_private / (1024 * 1024), 2),
        "io_read_mb": round(read_bytes / (1024 * 1024), 2),
        "io_write_mb": round(write_bytes / (1024 * 1024), 2),
    }

def terminate_target_processes(target: str) -> Dict[str, Any]:
    """
    Terminates all instances of the hooked process name or specific PID
    using Win32 TerminateProcess via ctypes.
    """
    if target == "ALL_SYSTEM":
        return {"success": False, "count": 0, "error": "CANNOT_KILL_SYSTEM"}

    stats = inspect_targeted_process(target)
    if not stats.get("found", False):
        return {"success": False, "count": 0, "error": "TARGET_NOT_FOUND"}

    TH32CS_SNAPPROCESS = 0x00000002
    PROCESS_TERMINATE = 0x0001
    h_snap = ctypes.windll.kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if h_snap == -1:
        return {"success": False, "count": 0, "error": "SNAPSHOT_FAILED"}

    pe = PROCESSENTRY32()
    pe.dwSize = ctypes.sizeof(PROCESSENTRY32)
    is_pid = target.isdigit()
    target_pid = int(target) if is_pid else None
    target_name = target.lower().encode("utf-8")
    
    killed_count = 0
    success = ctypes.windll.kernel32.Process32First(h_snap, ctypes.byref(pe))
    while success:
        match = (is_pid and pe.th32ProcessID == target_pid) or (not is_pid and target_name in pe.szExeFile.lower())
        if match:
            h_proc = ctypes.windll.kernel32.OpenProcess(PROCESS_TERMINATE, False, pe.th32ProcessID)
            if h_proc:
                if ctypes.windll.kernel32.TerminateProcess(h_proc, 1):
                    killed_count += 1
                ctypes.windll.kernel32.CloseHandle(h_proc)
        success = ctypes.windll.kernel32.Process32Next(h_snap, ctypes.byref(pe))

    ctypes.windll.kernel32.CloseHandle(h_snap)
    return {"success": killed_count > 0, "count": killed_count}


def get_top_memory_consumers(limit: int = 5) -> List[Dict[str, Any]]:
    """
    Identifies top working-set memory consumers via native Win32 Toolhelp32 & PSAPI.
    Zero external dependencies, ~3-5 ms execution time, all kernel handles closed deterministically.
    """
    if limit <= 0:
        return []

    TH32CS_SNAPPROCESS = 0x00000002
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    PROCESS_VM_READ = 0x0010

    h_snap = ctypes.windll.kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not h_snap or h_snap == -1:
        return []

    procs: List[Dict[str, Any]] = []
    pe = PROCESSENTRY32()
    pe.dwSize = ctypes.sizeof(PROCESSENTRY32)

    try:
        success = ctypes.windll.kernel32.Process32First(h_snap, ctypes.byref(pe))
        while success:
            pid = int(pe.th32ProcessID)
            if pid > 4:
                exe_name = pe.szExeFile.decode("utf-8", "ignore")
                h_proc = ctypes.windll.kernel32.OpenProcess(
                    PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_VM_READ, False, pid
                )
                if not h_proc:
                    h_proc = ctypes.windll.kernel32.OpenProcess(
                        PROCESS_QUERY_LIMITED_INFORMATION, False, pid
                    )
                if h_proc:
                    try:
                        pmc = PROCESS_MEMORY_COUNTERS_EX()
                        pmc.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS_EX)
                        if ctypes.windll.psapi.GetProcessMemoryInfo(
                            h_proc, ctypes.byref(pmc), pmc.cb
                        ):
                            ws_mb = round(pmc.WorkingSetSize / (1024 * 1024), 1)
                            if ws_mb >= 10.0:
                                procs.append(
                                    {
                                        "name": exe_name,
                                        "pid": pid,
                                        "working_set_mb": ws_mb,
                                    }
                                )
                    finally:
                        ctypes.windll.kernel32.CloseHandle(h_proc)
            success = ctypes.windll.kernel32.Process32Next(h_snap, ctypes.byref(pe))
    finally:
        ctypes.windll.kernel32.CloseHandle(h_snap)

    procs.sort(key=lambda item: item["working_set_mb"], reverse=True)
    return procs[:limit]


def trim_current_working_set() -> bool:
    """
    Evicts cold loader/DLL init pages from the current process working set to the OS standby list
    via Win32 K32EmptyWorkingSet / EmptyWorkingSet so the HUD stays strictly under the 60 MB ceiling.
    """
    try:
        k32 = ctypes.windll.kernel32
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        h_self = k32.GetCurrentProcess()
        if hasattr(k32, "K32EmptyWorkingSet"):
            k32.K32EmptyWorkingSet.argtypes = [wintypes.HANDLE]
            k32.K32EmptyWorkingSet.restype = wintypes.BOOL
            return bool(k32.K32EmptyWorkingSet(h_self))
        psapi = ctypes.windll.psapi
        psapi.EmptyWorkingSet.argtypes = [wintypes.HANDLE]
        psapi.EmptyWorkingSet.restype = wintypes.BOOL
        return bool(psapi.EmptyWorkingSet(h_self))
    except (AttributeError, OSError):
        return False

# --- Supervisory Consensus Core ---

class TriadSupervisor:
    DESTRUCTIVE_THROTTLE_REASONS = frozenset({"THERMAL", "PWR_CAP", "HW_SLOW"})
    TOP_MEMORY_TRIGGER_PCT = 65.0
    TOP_MEMORY_MIN_INTERVAL_SEC = 2.5

    def __init__(self) -> None:
        self.architect_dial = 1.0       # Strictness on RAM / Pagefile bounds
        self.shadowsmith_dial = 1.0     # Strictness on CPU / Core execution
        self.cadence_ms = 500           # Telemetry collection interval
        self.target_name = "ALL_SYSTEM"

        self._prev_idle = 0
        self._prev_kernel = 0
        self._prev_user = 0
        self._cpu_cache = 0.0
        self._top_mem_cache: List[Dict[str, Any]] = []
        self._top_mem_ts: float = 0.0

        # Hardware GPU Probe
        self.gpu_probe = NVMLDriverProbe(device_index=0)

    def compute_cpu_utilization(self) -> float:
        idle, kernel, user = read_system_cpu_times()
        if self._prev_idle == 0:
            self._prev_idle, self._prev_kernel, self._prev_user = idle, kernel, user
            return self._cpu_cache

        delta_idle = idle - self._prev_idle
        delta_kernel = kernel - self._prev_kernel
        delta_user = user - self._prev_user
        delta_total = delta_kernel + delta_user

        self._prev_idle, self._prev_kernel, self._prev_user = idle, kernel, user

        if delta_total > 0:
            utilization = 100.0 * (1.0 - (delta_idle / delta_total))
            self._cpu_cache = max(0.0, min(100.0, round(utilization, 1)))
        return self._cpu_cache

    def get_effective_ceilings(self) -> Dict[str, float]:
        """Computes active Triad consensus trip ceilings from current potentiometer dials."""
        arch = max(0.2, min(2.0, float(self.architect_dial)))
        shad = max(0.2, min(2.0, float(self.shadowsmith_dial)))
        return {
            "ram_pct": round(min(100.0, 85.0 / arch), 1),
            "arbiter_ram_pct": round(min(100.0, 75.0 / arch), 1),
            "cpu_pct": round(min(100.0, 80.0 / shad), 1),
            "arbiter_cpu_pct": round(min(100.0, 65.0 / shad), 1),
            "gpu_temp_c": round(82.0 / shad, 1),
            "vram_pct": round(min(100.0, 90.0 / shad), 1),
        }

    def evaluate_consensus(self, vitals: Dict[str, Any]) -> Tuple[str, Dict[str, bool]]:
        ram_ceiling = 85.0 / self.architect_dial
        cpu_ceiling = 80.0 / self.shadowsmith_dial
        gpu_temp_ceiling = 82.0 / self.shadowsmith_dial
        vram_ceiling = 90.0 / self.shadowsmith_dial

        # 1. Architect Node: Protects host RAM & OS memory ceilings
        architect_flag = vitals["system_ram"]["ram_pct"] > ram_ceiling

        # 2. Shadowsmith Node: Protects CPU velocity & GPU thermal/VRAM headroom
        gpu_stat = vitals.get("gpu", {})
        active_throttle_flags = set(gpu_stat.get("throttle_flags", []))
        has_destructive_throttling = bool(active_throttle_flags & self.DESTRUCTIVE_THROTTLE_REASONS)

        shadowsmith_flag = (
            vitals["system_cpu"] > cpu_ceiling or
            has_destructive_throttling or
            (gpu_stat.get("available", False) and (
                gpu_stat.get("temp_c", 0) > gpu_temp_ceiling or
                gpu_stat.get("vram_pct", 0) > vram_ceiling
            ))
        )

        # 3. Arbiter Node: Compound pressure failure
        arbiter_flag = (
            vitals["system_ram"]["ram_pct"] > (75.0 / self.architect_dial) and
            (vitals["system_cpu"] > (65.0 / self.shadowsmith_dial) or gpu_stat.get("temp_c", 0) > 75 or has_destructive_throttling)
        )

        votes = {
            "Architect": architect_flag,
            "Shadowsmith": shadowsmith_flag,
            "Arbiter": arbiter_flag,
        }
        active_count = sum(1 for v in votes.values() if v)

        if active_count >= 2:
            return "PANIC", votes
        elif active_count == 1:
            return "WARN", votes
        return "NOMINAL", votes

    def sample_telemetry(self) -> Dict[str, Any]:
        cpu = self.compute_cpu_utilization()
        mem = read_system_memory()
        gpu = self.gpu_probe.sample_gpu_vitals()

        proc_data = {}
        if self.target_name != "ALL_SYSTEM":
            proc_data = inspect_targeted_process(self.target_name)

        now_mono = time.monotonic()
        if mem.get("ram_pct", 0.0) >= self.TOP_MEMORY_TRIGGER_PCT:
            if not self._top_mem_cache or (now_mono - self._top_mem_ts) >= self.TOP_MEMORY_MIN_INTERVAL_SEC:
                self._top_mem_cache = get_top_memory_consumers(limit=5)
                self._top_mem_ts = now_mono
        else:
            self._top_mem_cache = []

        payload = {
            "system_cpu": cpu,
            "system_ram": mem,
            "gpu": gpu,
            "target": proc_data,
            "top_memory_consumers": list(self._top_mem_cache),
            "cadence_ms": self.cadence_ms,
            "timestamp": time.time(),
        }

        verdict, votes = self.evaluate_consensus(payload)
        payload["verdict"] = verdict
        payload["votes"] = votes
        return payload

    def shutdown(self) -> None:
        """Cleanly releases NVML driver handles."""
        if getattr(self, "gpu_probe", None) is not None:
            self.gpu_probe.shutdown()

    # Backward compatibility alias
    poll_cycle = sample_telemetry


def run_supervisor_daemon() -> None:
    """Headless continuous polling loop for Task Scheduler background service."""
    supervisor = TriadSupervisor()
    while True:
        try:
            supervisor.sample_telemetry()
        except Exception:
            pass
        time.sleep(supervisor.cadence_ms / 1000.0)


if __name__ == "__main__":
    run_supervisor_daemon()

