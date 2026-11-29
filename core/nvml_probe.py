"""
nvml_probe.py - Direct Ctypes Interface to NVIDIA Management Library (nvml.dll)
Decodes GPU clock, thermals, VRAM, and live hardware throttling bitmasks.
Zero external dependencies. Python 3.10+ standard library runtime.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
from typing import Dict, Any, Optional, List

# --- Ctypes Structs & Constants ---

class c_nvmlDevice_t(ctypes.c_void_p):
    pass

class c_nvmlMemory_t(ctypes.Structure):
    _fields_ = [
        ("total", ctypes.c_ulonglong),
        ("free", ctypes.c_ulonglong),
        ("used", ctypes.c_ulonglong),
    ]

class c_nvmlUtilization_t(ctypes.Structure):
    _fields_ = [
        ("gpu", ctypes.c_uint),
        ("memory", ctypes.c_uint),
    ]

NVML_TEMPERATURE_GPU = 0
NVML_CLOCK_GRAPHICS = 0
NVML_CLOCK_SM = 1
NVML_CLOCK_MEM = 2
NVML_SUCCESS = 0

# Throttle Reason Bitmasks
NVML_CLOCKS_THROTTLE_REASON_GPU_IDLE                    = 0x0000000000000001
NVML_CLOCKS_THROTTLE_REASON_APPLICATIONS_CLOCKS_SETTING = 0x0000000000000002
NVML_CLOCKS_THROTTLE_REASON_SW_POWER_CAP                = 0x0000000000000004
NVML_CLOCKS_THROTTLE_REASON_HW_SLOWDOWN                 = 0x0000000000000008
NVML_CLOCKS_THROTTLE_REASON_SYNC_BOOST                  = 0x0000000000000010
NVML_CLOCKS_THROTTLE_REASON_SW_THERMAL_SLOWDOWN         = 0x0000000000000020
NVML_CLOCKS_THROTTLE_REASON_HW_THERMAL_SLOWDOWN         = 0x0000000000000040
NVML_CLOCKS_THROTTLE_REASON_HW_POWER_BRAKE_SLOWDOWN     = 0x0000000000000080
NVML_CLOCKS_THROTTLE_REASON_DISPLAY_CLOCK_SETTING       = 0x0000000000000100


class NVMLDriverProbe:
    def __init__(self, device_index: int = 0) -> None:
        self.device_index = device_index
        self._nvml: Optional[ctypes.WinDLL] = None
        self._handle: Optional[c_nvmlDevice_t] = None
        self.available: bool = False
        self.device_name: str = "N/A"
        
        self._bootstrap_driver()

    def _bootstrap_driver(self) -> None:
        system32 = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32")
        dll_path = os.path.join(system32, "nvml.dll")

        if not os.path.exists(dll_path):
            return

        try:
            self._nvml = ctypes.WinDLL(dll_path)
            
            self._nvml.nvmlInit_v2.restype = ctypes.c_int
            self._nvml.nvmlShutdown.restype = ctypes.c_int
            
            self._nvml.nvmlDeviceGetHandleByIndex_v2.argtypes = [ctypes.c_uint, ctypes.POINTER(c_nvmlDevice_t)]
            self._nvml.nvmlDeviceGetHandleByIndex_v2.restype = ctypes.c_int
            
            self._nvml.nvmlDeviceGetName.argtypes = [c_nvmlDevice_t, ctypes.c_char_p, ctypes.c_uint]
            self._nvml.nvmlDeviceGetName.restype = ctypes.c_int
            
            self._nvml.nvmlDeviceGetMemoryInfo.argtypes = [c_nvmlDevice_t, ctypes.POINTER(c_nvmlMemory_t)]
            self._nvml.nvmlDeviceGetMemoryInfo.restype = ctypes.c_int
            
            self._nvml.nvmlDeviceGetTemperature.argtypes = [c_nvmlDevice_t, ctypes.c_int, ctypes.POINTER(ctypes.c_uint)]
            self._nvml.nvmlDeviceGetTemperature.restype = ctypes.c_int
            
            self._nvml.nvmlDeviceGetClockInfo.argtypes = [c_nvmlDevice_t, ctypes.c_int, ctypes.POINTER(ctypes.c_uint)]
            self._nvml.nvmlDeviceGetClockInfo.restype = ctypes.c_int
            
            self._nvml.nvmlDeviceGetUtilizationRates.argtypes = [c_nvmlDevice_t, ctypes.POINTER(c_nvmlUtilization_t)]
            self._nvml.nvmlDeviceGetUtilizationRates.restype = ctypes.c_int
            
            self._nvml.nvmlDeviceGetPowerUsage.argtypes = [c_nvmlDevice_t, ctypes.POINTER(ctypes.c_uint)]
            self._nvml.nvmlDeviceGetPowerUsage.restype = ctypes.c_int

            self._nvml.nvmlDeviceGetCurrentClocksThrottleReasons.argtypes = [c_nvmlDevice_t, ctypes.POINTER(ctypes.c_ulonglong)]
            self._nvml.nvmlDeviceGetCurrentClocksThrottleReasons.restype = ctypes.c_int

            if self._nvml.nvmlInit_v2() == NVML_SUCCESS:
                handle = c_nvmlDevice_t()
                if self._nvml.nvmlDeviceGetHandleByIndex_v2(self.device_index, ctypes.byref(handle)) == NVML_SUCCESS:
                    self._handle = handle
                    name_buf = ctypes.create_string_buffer(64)
                    if self._nvml.nvmlDeviceGetName(self._handle, name_buf, 64) == NVML_SUCCESS:
                        self.device_name = name_buf.value.decode("utf-8", "ignore")
                    self.available = True
        except (OSError, AttributeError):
            self.available = False

    def _decode_throttle_reasons(self, mask: int) -> List[str]:
        flags = []
        if mask & NVML_CLOCKS_THROTTLE_REASON_HW_THERMAL_SLOWDOWN or mask & NVML_CLOCKS_THROTTLE_REASON_SW_THERMAL_SLOWDOWN:
            flags.append("THERMAL")
        if mask & NVML_CLOCKS_THROTTLE_REASON_SW_POWER_CAP or mask & NVML_CLOCKS_THROTTLE_REASON_HW_POWER_BRAKE_SLOWDOWN:
            flags.append("PWR_CAP")
        if mask & NVML_CLOCKS_THROTTLE_REASON_HW_SLOWDOWN:
            flags.append("HW_SLOW")
        if mask & NVML_CLOCKS_THROTTLE_REASON_GPU_IDLE:
            flags.append("IDLE")
        return flags

    def sample_gpu_vitals(self) -> Dict[str, Any]:
        if not self.available or not self._handle or not self._nvml:
            return {
                "available": False,
                "name": "N/A",
                "temp_c": 0,
                "clock_core_mhz": 0,
                "clock_mem_mhz": 0,
                "gpu_util_pct": 0,
                "vram_used_mb": 0.0,
                "vram_total_mb": 0.0,
                "vram_pct": 0.0,
                "power_w": 0.0,
                "throttle_flags": [],
            }

        temp = ctypes.c_uint()
        self._nvml.nvmlDeviceGetTemperature(self._handle, NVML_TEMPERATURE_GPU, ctypes.byref(temp))

        clock_core = ctypes.c_uint()
        self._nvml.nvmlDeviceGetClockInfo(self._handle, NVML_CLOCK_GRAPHICS, ctypes.byref(clock_core))

        clock_mem = ctypes.c_uint()
        self._nvml.nvmlDeviceGetClockInfo(self._handle, NVML_CLOCK_MEM, ctypes.byref(clock_mem))

        util = c_nvmlUtilization_t()
        self._nvml.nvmlDeviceGetUtilizationRates(self._handle, ctypes.byref(util))

        mem = c_nvmlMemory_t()
        self._nvml.nvmlDeviceGetMemoryInfo(self._handle, ctypes.byref(mem))
        
        power = ctypes.c_uint()
        self._nvml.nvmlDeviceGetPowerUsage(self._handle, ctypes.byref(power))

        throttle_mask = ctypes.c_ulonglong()
        ret = self._nvml.nvmlDeviceGetCurrentClocksThrottleReasons(self._handle, ctypes.byref(throttle_mask))
        throttle_flags = self._decode_throttle_reasons(throttle_mask.value) if ret == NVML_SUCCESS else []

        vram_used_mb = mem.used / (1024 * 1024)
        vram_total_mb = mem.total / (1024 * 1024)
        vram_pct = (mem.used / mem.total * 100.0) if mem.total > 0 else 0.0

        return {
            "available": True,
            "name": self.device_name,
            "temp_c": int(temp.value),
            "clock_core_mhz": int(clock_core.value),
            "clock_mem_mhz": int(clock_mem.value),
            "gpu_util_pct": int(util.gpu),
            "vram_used_mb": round(vram_used_mb, 1),
            "vram_total_mb": round(vram_total_mb, 1),
            "vram_pct": round(vram_pct, 1),
            "power_w": round(power.value / 1000.0, 1),
            "throttle_flags": throttle_flags,
        }

    def shutdown(self) -> None:
        if self._nvml and self.available:
            try:
                self._nvml.nvmlShutdown()
            except OSError:
                pass
            self.available = False
