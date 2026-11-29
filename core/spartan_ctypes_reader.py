r"""
Win32 Ctypes Shared Memory Reader for Snappable Iron HUD
Target: B:\UniversalIronHUD\ui\snappable_iron_hud.py
Zero-overhead Win32 kernel-mapped memory reader bypassing Python file handles.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from pathlib import Path
import struct
import sys
import time
import zlib

# Win32 Kernel32 Configuration
if sys.platform == "win32":
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    GENERIC_READ = 0x80000000
    FILE_SHARE_READ = 0x00000001
    FILE_SHARE_WRITE = 0x00000002
    FILE_SHARE_DELETE = 0x00000004
    OPEN_EXISTING = 3
    FILE_ATTRIBUTE_NORMAL = 0x00000080
    INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value
    PAGE_READONLY = 0x02
    FILE_MAP_READ = 0x0004

    CreateFileW = kernel32.CreateFileW
    CreateFileW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
        wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE
    ]
    CreateFileW.restype = wintypes.HANDLE

    CreateFileMappingW = kernel32.CreateFileMappingW
    CreateFileMappingW.argtypes = [
        wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
        wintypes.DWORD, wintypes.DWORD, wintypes.LPCWSTR
    ]
    CreateFileMappingW.restype = wintypes.HANDLE

    MapViewOfFile = kernel32.MapViewOfFile
    MapViewOfFile.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_size_t]
    MapViewOfFile.restype = wintypes.LPVOID

    UnmapViewOfFile = kernel32.UnmapViewOfFile
    UnmapViewOfFile.argtypes = [wintypes.LPCVOID]
    UnmapViewOfFile.restype = wintypes.BOOL

    CloseHandle = kernel32.CloseHandle
    CloseHandle.argtypes = [wintypes.HANDLE]
    CloseHandle.restype = wintypes.BOOL
else:
    kernel32 = None
    INVALID_HANDLE_VALUE = -1

STRUCT_FORMAT_BODY = "<IIQfffffffHHH10s"
STRUCT_FORMAT_FULL = "<IIQfffffffHHH10sI"
SPARTAN_MAGIC = 0x53505254


class Win32SpartanReader:
    """Zero-overhead Win32 kernel-mapped memory reader for the Spartan binary IPC file."""

    def __init__(self, file_path: str = r"B:\Charge_Engine\spartan_state.bin"):
        self.file_path = file_path
        self.h_file = INVALID_HANDLE_VALUE
        self.h_map = INVALID_HANDLE_VALUE
        self.p_view = None
        self._is_mapped = False

    def map_view(self) -> bool:
        if not Path(self.file_path).exists() or not kernel32:
            return False

        self.h_file = CreateFileW(
            self.file_path,
            GENERIC_READ,
            FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
            None,
            OPEN_EXISTING,
            FILE_ATTRIBUTE_NORMAL,
            None
        )
        if not self.h_file or self.h_file == INVALID_HANDLE_VALUE:
            self.h_file = INVALID_HANDLE_VALUE
            return False

        self.h_map = CreateFileMappingW(
            self.h_file,
            None,
            PAGE_READONLY,
            0,
            64,
            None
        )
        if not self.h_map:
            CloseHandle(self.h_file)
            self.h_file = INVALID_HANDLE_VALUE
            return False

        self.p_view = MapViewOfFile(self.h_map, FILE_MAP_READ, 0, 0, 64)
        if not self.p_view:
            CloseHandle(self.h_map)
            CloseHandle(self.h_file)
            self.h_file = INVALID_HANDLE_VALUE
            self.h_map = INVALID_HANDLE_VALUE
            return False

        self._is_mapped = True
        return True

    def read_telemetry(self) -> dict | None:
        """
        Reads and validates the 64-byte frame via scoped Win32 MapViewOfFile + CRC32,
        releasing section handles in `finally` so atomic `os.replace()` writers never hit WinError 5.
        """
        if not self._is_mapped and not self.map_view():
            return None
        try:
            raw_bytes = ctypes.string_at(self.p_view, 64)
        finally:
            self.close()

        if len(raw_bytes) != 64:
            return None

        body, tail = raw_bytes[:60], raw_bytes[60:]
        (expected_crc,) = struct.unpack("<I", tail)
        actual_crc = zlib.crc32(body) & 0xFFFFFFFF

        if actual_crc != expected_crc:
            return None  # Torn write detected; drop frame safely

        unpacked = struct.unpack(STRUCT_FORMAT_BODY, body)
        magic = unpacked[0]
        if magic != SPARTAN_MAGIC:
            return None

        return {
            "magic": magic,
            "state_enum": unpacked[1],
            "timestamp_ns": unpacked[2],
            "charge_pct": unpacked[3],
            "lattice_integrity": unpacked[4],
            "throttle_delay": unpacked[5],
            "cycle_count": unpacked[6],
            "gpu_temp_c": round(unpacked[7], 2),
            "gpu_power_w": round(unpacked[8], 2),
            "gpu_vram_used_mb": round(unpacked[9], 2),
            "gpu_vram_pct": round(unpacked[10] / 100.0, 2),
            "gpu_util_pct": round(unpacked[11] / 100.0, 2),
            "gpu_clock_mhz": unpacked[12],
        }

    def close(self):
        if self.p_view:
            UnmapViewOfFile(self.p_view)
            self.p_view = None
        if self.h_map and self.h_map != INVALID_HANDLE_VALUE:
            CloseHandle(self.h_map)
        self.h_map = INVALID_HANDLE_VALUE
        if self.h_file and self.h_file != INVALID_HANDLE_VALUE:
            CloseHandle(self.h_file)
        self.h_file = INVALID_HANDLE_VALUE
        self._is_mapped = False

    def __del__(self):
        self.close()


if __name__ == "__main__":
    reader = Win32SpartanReader()
    data = reader.read_telemetry()
    print("[*] Win32SpartanReader Live Sample:", data)
    reader.close()
