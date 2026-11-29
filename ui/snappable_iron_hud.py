"""
snappable_iron_hud.py - Snappable, DPI-Aware Telemetry Surface
Zero third-party dependencies. Python 3.10+ standard library.
"""
from __future__ import annotations

from collections.abc import Mapping
import ctypes
from ctypes import wintypes
import json
import mmap
import os
from pathlib import Path
import struct
import sys
import threading
import time
import tkinter as tk
from typing import Dict, Any, Tuple, List, Optional
import zlib

CONFIG_PATH = Path(__file__).resolve().parent.parent / "config.json"
TEMP_CONFIG_PATH = Path(__file__).resolve().parent.parent / "config.json.tmp"
SPARTAN_IPC_FILE = Path(r"B:\Charge_Engine\spartan_state.bin")
SPARTAN_IPC_MAGIC = 0x53505254  # 'SPRT'
TCIP_RING_NAME = "prompt_engine_tcip"
TRIAD_STANDBY_TEXT = "TRIAD: STANDBY [ENGINE OFFLINE]"
TRIAD_STANDBY_FG = "#64748B"
TARPIT_TELEMETRY_DIR = Path(r"B:\tarpit-transmuter\telemetry")
TARPIT_PULSE_FILE = TARPIT_TELEMETRY_DIR / "tarpit_pulse.json"
TRANSMUTER_PULSE_FILE = TARPIT_TELEMETRY_DIR / "transmuter_pulse.json"
TARPIT_STANDBY_TEXT = "TARPIT: STANDBY [LURE OFFLINE]"
TARPIT_STANDBY_FG = "#64748B"
HUD_MUTEX_NAME = "Local\\UniversalIronHUD_SingleInstance_Mutex"

PRESET_PROFILES: Dict[str, Dict[str, Any]] = {
    "SYS": {"target": "ALL_SYSTEM", "architect": 1.0, "shadowsmith": 1.0, "cadence_ms": 500},
    "DEV": {"target": "python.exe", "architect": 1.1, "shadowsmith": 1.1, "cadence_ms": 400},
    "GAME": {"target": "Stalker2-Win64-Shipping.exe", "architect": 1.2, "shadowsmith": 1.3, "cadence_ms": 250},
    "3D": {"target": "blender.exe", "architect": 1.2, "shadowsmith": 1.2, "cadence_ms": 300},
    "MEDIA": {"target": "resolve.exe", "architect": 1.1, "shadowsmith": 1.2, "cadence_ms": 400},
}

_K32_SHARED_IO: Any = None
_INVALID_HANDLE_VALUE: int = -1
if sys.platform == "win32":
    _k32_io = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32_io.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    _k32_io.CreateFileW.restype = wintypes.HANDLE
    _k32_io.ReadFile.argtypes = [
        wintypes.HANDLE,
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        wintypes.LPVOID,
    ]
    _k32_io.ReadFile.restype = wintypes.BOOL
    _k32_io.CloseHandle.argtypes = [wintypes.HANDLE]
    _k32_io.CloseHandle.restype = wintypes.BOOL
    _K32_SHARED_IO = _k32_io
    _INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value or -1

# --- 1. Enforce Per-Monitor v2 DPI Awareness ---

def _apply_dpi_policy() -> None:
    try:
        # Windows 10 Version 1703+ DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except (AttributeError, OSError):
        try:
            # Fallback: Windows 8.1+ PROCESS_PER_MONITOR_DPI_AWARE
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except (AttributeError, OSError):
            ctypes.windll.user32.SetProcessDPIAware()

_apply_dpi_policy()

# Ensure package root is in sys.path
PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

CORE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "core"))
if CORE_DIR not in sys.path:
    sys.path.insert(0, CORE_DIR)

from core.iron_gateway_core import (
    TriadSupervisor,
    terminate_target_processes,
    trim_current_working_set,
)
from core.triad_prefetch_medium import SharedMemoryRing, TcipFrame
from spartan_ctypes_reader import Win32SpartanReader


def acquire_single_instance_mutex(mutex_name: str = HUD_MUTEX_NAME) -> int | None:
    """
    Acquires a Win32 Named Mutex so duplicate Launch_HUD.bat invocations exit cleanly
    before allocating Tkinter/NVML resources or colliding on Alt+` RegisterHotKey.
    """
    if sys.platform != "win32":
        return 1
    ERROR_ALREADY_EXISTS = 183
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    k32.CreateMutexW.restype = wintypes.HANDLE
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CloseHandle.restype = wintypes.BOOL

    handle = k32.CreateMutexW(None, False, mutex_name)
    if not handle:
        return None
    if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        k32.CloseHandle(handle)
        return None
    return int(handle)


def release_single_instance_mutex(handle: int | None) -> None:
    """Releases a previously acquired Win32 Named Mutex handle."""
    if sys.platform == "win32" and handle:
        try:
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            k32.CloseHandle.restype = wintypes.BOOL
            k32.CloseHandle(wintypes.HANDLE(handle))
        except Exception:
            pass


def format_tcip_triad_readout(frame: Mapping[str, Any] | None) -> Tuple[str, str]:
    """Formats live ARCHITECT/SHADOWSMITH/ARBITER states, gradients, and zero_point_hash."""
    if not frame:
        return TRIAD_STANDBY_TEXT, TRIAD_STANDBY_FG

    try:
        zp_hash = str(frame["zero_point_hash"])
        cycle = int(frame.get("cycle", 0))
        arch = frame["ARCHITECT"]
        shad = frame["SHADOWSMITH"]
        arbi = frame["ARBITER"]

        arch_state = str(arch["state"])
        arch_grad = int(arch["gradient"])
        shad_state = str(shad["state"])
        shad_grad = int(shad["gradient"])
        arbi_state = str(arbi["state"])
        arbi_grad = int(arbi["gradient"])
    except (KeyError, TypeError, ValueError):
        return TRIAD_STANDBY_TEXT, TRIAD_STANDBY_FG

    if not zp_hash:
        return TRIAD_STANDBY_TEXT, TRIAD_STANDBY_FG

    if arbi_state == "LOCKED":
        headline = "LOCKED"
        fg = "#F43F5E"
    elif "YIELDING" in (arch_state, shad_state, arbi_state):
        headline = "YIELDING"
        fg = "#F59E0B"
    else:
        headline = "LIVE"
        fg = "#10B981"

    text = (
        f"TRIAD: {headline} [CYC:{cycle} | ZP:{zp_hash}]\n"
        f"ARCHITECT: {arch_state} (grad:{arch_grad:+d})\n"
        f"SHADOWSMITH: {shad_state} (grad:{shad_grad:+d})\n"
        f"ARBITER: {arbi_state} (grad:{arbi_grad:+d})"
    )
    return text, fg


def read_shared_json_pulse(path: Path, max_bytes: int = 16384) -> Dict[str, Any] | None:
    """
    Reads a JSON telemetry file using Win32 FILE_SHARE_READ|WRITE|DELETE (0x07)
    so atomic `os.replace()` writers in `tarpit-transmuter` never hit WinError 5.
    """
    if sys.platform == "win32" and _K32_SHARED_IO is not None:
        GENERIC_READ = 0x80000000
        SHARE_ALL = 0x00000001 | 0x00000002 | 0x00000004  # READ | WRITE | DELETE
        OPEN_EXISTING = 3
        FILE_ATTRIBUTE_NORMAL = 0x00000080

        handle = _K32_SHARED_IO.CreateFileW(
            str(path),
            GENERIC_READ,
            SHARE_ALL,
            None,
            OPEN_EXISTING,
            FILE_ATTRIBUTE_NORMAL,
            None,
        )
        if not handle or int(handle) == _INVALID_HANDLE_VALUE:
            return None
        try:
            buf = ctypes.create_string_buffer(max_bytes)
            bytes_read = wintypes.DWORD(0)
            ok = _K32_SHARED_IO.ReadFile(
                handle,
                buf,
                max_bytes,
                ctypes.byref(bytes_read),
                None,
            )
            if not ok or bytes_read.value == 0:
                return None
            raw_text = buf.raw[: bytes_read.value].decode("utf-8", errors="strict")
        except (OSError, UnicodeDecodeError):
            return None
        finally:
            _K32_SHARED_IO.CloseHandle(handle)
    else:
        try:
            raw_text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return None

    try:
        parsed = json.loads(raw_text)
    except (json.JSONDecodeError, ValueError, TypeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def format_tarpit_transmuter_readout(
    tarpit: Mapping[str, Any] | None,
    transmuter_data: Mapping[str, Any] | None,
    *,
    now_utc: float | None = None,
    stale_after_sec: float = 15.0,
) -> Tuple[str, str]:
    """Formats live tarpit_pulse.json and transmuter_pulse.json into a non-blocking HUD tile."""
    if not tarpit and not transmuter_data:
        return TARPIT_STANDBY_TEXT, TARPIT_STANDBY_FG

    ref_now = time.time() if now_utc is None else float(now_utc)
    t_state = "OFFLINE"
    if tarpit:
        try:
            raw_t_state = str(tarpit.get("state", "NOMINAL"))
            active = int(tarpit.get("active_connections", 0))
            max_c = int(tarpit.get("max_connections", 32))
            util = float(tarpit.get("utilization_pct", 0.0))
            captured = int(tarpit.get("captured_count", 0))
            shed = int(tarpit.get("shed_count", 0))
            ts_val = float(tarpit.get("ts_utc", 0.0))
            if raw_t_state != "STOPPED" and ts_val > 0.0 and (ref_now - ts_val) > stale_after_sec:
                t_state = "STALE"
            else:
                t_state = raw_t_state
            line_tarpit = (
                f"TARPIT: {t_state} [ACT:{active}/{max_c} ({util:.0f}%) | "
                f"CAP:{captured} | SHED:{shed}]"
            )
        except (TypeError, ValueError):
            t_state = "CORRUPT"
            line_tarpit = "TARPIT: CORRUPT [INVALID PULSE]"
    else:
        line_tarpit = "TARPIT: OFFLINE [NO LURE PULSE]"

    x_state = "STANDBY"
    if transmuter_data:
        try:
            x_state = str(transmuter_data.get("state", "NOMINAL"))
            exported = int(transmuter_data.get("exported_signatures", 0))
            accepted = int(transmuter_data.get("accepted", 0))
            quar = int(transmuter_data.get("total_quarantined", 0))
            line_xmuter = (
                f"XMUTER: {x_state} [SIGS:{exported} | ACC:{accepted} | QUAR:{quar}]"
            )
        except (TypeError, ValueError):
            x_state = "CORRUPT"
            line_xmuter = "XMUTER: CORRUPT [INVALID PULSE]"
    else:
        line_xmuter = "XMUTER: STANDBY [AWAITING SWEEP]"

    states = (t_state, x_state)
    if any(s in ("SHEDDING_ARBITER_LOCKED", "HOLD_ARBITER_LOCKED", "CORRUPT") for s in states):
        fg = "#F43F5E"
    elif any(
        s in ("BACKPRESSURE_YIELDING", "QUARANTINE_FILTERED", "EXPORT_LOCKED_DEFERRED", "STALE")
        for s in states
    ):
        fg = "#F59E0B"
    elif "NOMINAL" in states:
        fg = "#10B981"
    else:
        fg = TARPIT_STANDBY_FG

    return f"{line_tarpit}\n{line_xmuter}", fg


def format_ceiling_readout(architect_dial: float, shadowsmith_dial: float) -> str:
    """Formats live Triad trip ceilings from Architect & Shadowsmith potentiometer dials."""
    arch = max(0.2, min(2.0, float(architect_dial)))
    shad = max(0.2, min(2.0, float(shadowsmith_dial)))
    ram_ceil = min(100.0, 85.0 / arch)
    cpu_ceil = min(100.0, 80.0 / shad)
    temp_ceil = 82.0 / shad
    vram_ceil = min(100.0, 90.0 / shad)
    return (
        f"CEIL: RAM {ram_ceil:.0f}% | CPU {cpu_ceil:.0f}% | "
        f"GPU {temp_ceil:.0f}°C | VRAM {vram_ceil:.0f}%"
    )


def format_hw_consensus_readout(
    verdict: str | None,
    votes: Mapping[str, Any] | None,
) -> Tuple[str, str]:
    """Formats local hardware TriadSupervisor verdict and node votes."""
    v_map = votes if isinstance(votes, Mapping) else {}
    a = int(bool(v_map.get("Architect", False)))
    s = int(bool(v_map.get("Shadowsmith", False)))
    r = int(bool(v_map.get("Arbiter", False)))
    vote_tag = f"A:{a} S:{s} R:{r}"

    if verdict == "PANIC":
        return f"HW GATE: PANIC TRIP [{vote_tag}]", "#F43F5E"
    if verdict == "WARN":
        return f"HW GATE: ANOMALY WARN [{vote_tag}]", "#F59E0B"
    return f"HW GATE: NOMINAL [{vote_tag}]", "#10B981"


def format_top_memory_readout(
    consumers: List[Mapping[str, Any]] | None,
    max_items: int = 3,
) -> str:
    """Formats top working-set memory consumers when RAM load >= 65%."""
    if not consumers or max_items <= 0:
        return ""
    parts: List[str] = []
    for item in consumers[:max_items]:
        name = str(item.get("name", "?"))
        if name.lower().endswith(".exe"):
            name = name[:-4]
        if len(name) > 12:
            name = name[:12]
        ws = float(item.get("working_set_mb", 0.0))
        parts.append(f"{name}:{ws:.0f}M")
    return f"TOP RAM: {' | '.join(parts)}" if parts else ""

# --- 2. Multi-Monitor Work Area Resolution ---

class RECT(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]

class MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", RECT),
        ("rcWork", RECT),
        ("dwFlags", wintypes.DWORD),
    ]

MonitorEnumProc = ctypes.WINFUNCTYPE(
    ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(RECT), ctypes.c_void_p
)

def get_all_monitors_workareas() -> List[Tuple[int, int, int, int]]:
    """Enumerate all connected physical displays and retrieve precise workareas (rcWork)."""
    monitors: List[Tuple[int, int, int, int]] = []
    def _enum_cb(h_mon, hdc, lprc, lparam):
        mi = MONITORINFO()
        mi.cbSize = ctypes.sizeof(MONITORINFO)
        if ctypes.windll.user32.GetMonitorInfoW(h_mon, ctypes.byref(mi)):
            monitors.append((mi.rcWork.left, mi.rcWork.top, mi.rcWork.right, mi.rcWork.bottom))
        return 1

    cb = MonitorEnumProc(_enum_cb)
    ctypes.windll.user32.EnumDisplayMonitors(None, None, cb, 0)
    return monitors

def get_active_monitor_workarea(hwnd: int) -> Tuple[int, int, int, int]:
    MONITOR_DEFAULTTONEAREST = 2
    h_mon = ctypes.windll.user32.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST)
    if h_mon:
        mi = MONITORINFO()
        mi.cbSize = ctypes.sizeof(MONITORINFO)
        if ctypes.windll.user32.GetMonitorInfoW(h_mon, ctypes.byref(mi)):
            return (mi.rcWork.left, mi.rcWork.top, mi.rcWork.right, mi.rcWork.bottom)

    # Secondary fallback to primary display
    rect = RECT()
    ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0)
    return (rect.left, rect.top, rect.right, rect.bottom)

# --- 3. Micro-Gauge Visual Component ---

class MicroGauge(tk.Frame):
    """
    Sub-millisecond horizontal telemetry bar graph using native Tkinter Canvas.
    Renders background troughs, percentage fills, and threshold color gradients.
    """
    def __init__(self, parent, label: str, unit: str = "%", width: int = 140, height: int = 8, **kwargs):
        super().__init__(parent, bg="#0B0D10", **kwargs)
        self.label_text = label
        self.unit = unit
        self.bar_w = width
        self.bar_h = height

        self.lbl_tag = tk.Label(
            self, text=f"{label:<4}", fg="#94A3B8", bg="#0B0D10",
            font=("Consolas", 8, "bold"), width=5, anchor="w"
        )
        self.lbl_tag.pack(side=tk.LEFT)

        self.canvas = tk.Canvas(
            self, width=self.bar_w, height=self.bar_h, bg="#1E293B",
            highlightthickness=0, bd=0
        )
        self.canvas.pack(side=tk.LEFT, padx=(4, 6))

        self.bar_rect = self.canvas.create_rectangle(0, 0, 0, self.bar_h, fill="#38BDF8", width=0)

        self.lbl_val = tk.Label(
            self, text=f"0{unit}", fg="#F8FAFC", bg="#0B0D10",
            font=("Consolas", 8), width=8, anchor="e"
        )
        self.lbl_val.pack(side=tk.LEFT)

    def set_value(self, val: float, max_val: float = 100.0, custom_text: str | None = None) -> None:
        pct = max(0.0, min(1.0, val / max_val if max_val > 0 else 0.0))
        fill_pixels = int(pct * self.bar_w)

        # Dynamic Thermal / Load Palette
        if pct >= 0.85:
            color = "#F43F5E"  # Crimson
        elif pct >= 0.70:
            color = "#F59E0B"  # Amber
        else:
            color = "#38BDF8"  # Cold Blue / Cyan

        self.canvas.coords(self.bar_rect, 0, 0, fill_pixels, self.bar_h)
        self.canvas.itemconfig(self.bar_rect, fill=color)

        display_str = custom_text if custom_text is not None else f"{val:4.1f}{self.unit}"
        self.lbl_val.configure(text=display_str, fg=color if pct >= 0.70 else "#F8FAFC")

# --- 4. UI Implementation ---

class SnappableIronHUD(tk.Tk):
    def __init__(self, supervisor: TriadSupervisor) -> None:
        super().__init__()
        self.core = supervisor

        # Window Frame Initialization
        self.overrideredirect(True)
        self.attributes("-topmost", True)
        self.configure(bg="#0B0D10")

        self._configure_taskbar_presence()
        self._init_opacity_controller(idle_alpha=0.35, active_alpha=0.95)
        self._init_hotkey_state()

        # Operational State
        self.is_collapsed = False
        self.is_visible = True
        self.snap_threshold = 25
        self.drag_start_x = 0
        self.drag_start_y = 0
        self.is_rendering = False
        self.spartan_reader = Win32SpartanReader(str(SPARTAN_IPC_FILE))
        self.last_valid_frame: dict | None = None
        self.tcip_ring_name: str = TCIP_RING_NAME
        self.tcip_ring: SharedMemoryRing | None = None
        self.last_tcip_frame: TcipFrame | None = None
        self.tarpit_pulse_path: Path = TARPIT_PULSE_FILE
        self.transmuter_pulse_path: Path = TRANSMUTER_PULSE_FILE
        self.last_tarpit_pulses: tuple[Dict[str, Any] | None, Dict[str, Any] | None] = (None, None)

        # Component Trees
        self._build_header_surface()
        self._build_telemetry_surface()
        self._build_potentiometer_surface()
        self._load_tuning_state()

        # Window protocols
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        # Global Hotkey Hook (Alt + ` / ~)
        self._hotkey_thread_id: int = 0
        self.hotkey_thread = threading.Thread(target=self._hotkey_listener_loop, daemon=True)
        self.hotkey_thread.start()

        # Background Thread Setup
        self.active = True
        self.poller_thread = threading.Thread(target=self._background_poller, daemon=True)
        self.poller_thread.start()

        # Initialize position from config or fallback dock
        init_x, init_y = self._load_dock_position()
        self.update_idletasks()
        w = max(self.winfo_width(), 320)
        h = max(self.winfo_height(), self.winfo_reqheight(), 310)
        if init_x is not None and init_y is not None:
            self.geometry(f"{w}x{h}+{init_x}+{init_y}")
        else:
            self.snap_dock("TR")

        # Evict cold DLL/loader initialization pages to enforce <60 MB working-set invariant
        self.after(400, trim_current_working_set)

    def _get_hwnd(self) -> int:
        hwnd = ctypes.windll.user32.GetParent(self.winfo_id())
        return hwnd if hwnd else self.winfo_id()

    def _configure_taskbar_presence(self) -> None:
        # WS_EX_TOOLWINDOW: Removes icon from the taskbar and Alt+Tab queue
        GWL_EXSTYLE = -20
        WS_EX_TOOLWINDOW = 0x00000080
        WS_EX_APPWINDOW = 0x00040000
        self.update_idletasks()
        hwnd = self._get_hwnd()
        style = ctypes.windll.user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        style = (style | WS_EX_TOOLWINDOW) & ~WS_EX_APPWINDOW
        ctypes.windll.user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style)

    def _init_opacity_controller(self, idle_alpha: float = 0.35, active_alpha: float = 0.95, step: float = 0.08, interval_ms: int = 15) -> None:
        """Initializes non-blocking alpha-blending controller."""
        self._alpha_idle = idle_alpha
        self._alpha_active = active_alpha
        self._alpha_current = active_alpha
        self._alpha_step = step
        self._alpha_interval_ms = interval_ms
        self._fade_job = None

        # Set initial resting state
        self.attributes("-alpha", self._alpha_idle)
        self._alpha_current = self._alpha_idle

        # Bind pointer boundary crossings
        self.bind("<Enter>", self._on_mouse_enter)
        self.bind("<Leave>", self._on_mouse_leave)

    def _load_dock_position(self, default_x: int = 20, default_y: int = 20) -> Tuple[int, int]:
        """Loads and sanitizes cached coordinates against active monitor topology."""
        if not CONFIG_PATH.exists():
            return default_x, default_y
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
                x = int(data.get("x", default_x))
                y = int(data.get("y", default_y))

                # Verify coordinates are visible within at least one connected display
                monitors = get_all_monitors_workareas()
                is_visible = False
                for m in monitors:
                    # m is either tuple (left, top, right, bottom) or dict
                    if isinstance(m, (tuple, list)):
                        m_left, m_top, m_right, m_bottom = m[0], m[1], m[2], m[3]
                    elif isinstance(m, dict):
                        m_left, m_top, m_right, m_bottom = m["left"], m["top"], m["right"], m["bottom"]
                    else:
                        continue

                    if (m_left <= x < m_right) and (m_top <= y < m_bottom):
                        is_visible = True
                        break
                return (x, y) if is_visible else (default_x, default_y)
        except Exception:
            return default_x, default_y

    def _load_tuning_state(self) -> None:
        """Restores optional potentiometer dials, idle alpha, and target hook from config.json."""
        if not CONFIG_PATH.exists():
            return
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                return

            if "architect_dial" in data:
                arch = max(0.2, min(2.0, round(float(data["architect_dial"]), 2)))
                self.core.architect_dial = arch
                if "scale_arch" in self.__dict__:
                    self.scale_arch.set(arch)

            if "shadowsmith_dial" in data:
                shad = max(0.2, min(2.0, round(float(data["shadowsmith_dial"]), 2)))
                self.core.shadowsmith_dial = shad
                if "scale_shad" in self.__dict__:
                    self.scale_shad.set(shad)

            if "cadence_ms" in data:
                cad = max(100, min(2000, int(float(data["cadence_ms"]))))
                self.core.cadence_ms = cad
                if "scale_cad" in self.__dict__:
                    self.scale_cad.set(cad)

            if "idle_alpha" in data:
                alpha = max(0.15, min(0.95, round(float(data["idle_alpha"]), 2)))
                self._alpha_idle = alpha
                self._alpha_current = alpha
                try:
                    self.attributes("-alpha", alpha)
                except Exception:
                    pass
                if "scale_alpha" in self.__dict__:
                    self.scale_alpha.set(alpha)

            if "target_name" in data and isinstance(data["target_name"], str):
                tgt = data["target_name"].strip() or "ALL_SYSTEM"
                self.core.target_name = tgt
                if "target_input" in self.__dict__:
                    self.target_input.set(tgt)

            self._refresh_ceiling_readout()
        except Exception:
            pass

    def _save_dock_position(self) -> None:
        """Atomically persists window geometry and potentiometer state to config.json via NTFS swap."""
        temp_config_path = CONFIG_PATH.with_name(
            f"config.{os.getpid()}.{threading.get_ident()}.tmp"
        )
        try:
            self.update_idletasks()
            payload: Dict[str, Any] = {
                "x": int(self.winfo_x()),
                "y": int(self.winfo_y()),
            }
            core = self.__dict__.get("core")
            if core is not None:
                payload["architect_dial"] = round(float(getattr(core, "architect_dial", 1.0)), 2)
                payload["shadowsmith_dial"] = round(float(getattr(core, "shadowsmith_dial", 1.0)), 2)
                payload["cadence_ms"] = int(getattr(core, "cadence_ms", 500))
                payload["target_name"] = str(getattr(core, "target_name", "ALL_SYSTEM"))
            if "_alpha_idle" in self.__dict__:
                payload["idle_alpha"] = round(float(self._alpha_idle), 2)

            # 1. Write payload to PID/TID-isolated temporary staging file
            with open(temp_config_path, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2)
                f.flush()
                os.fsync(f.fileno())

            # 2. Atomic filesystem replace with micro-backoff against transient WinError 5 locks
            for attempt in range(3):
                try:
                    os.replace(temp_config_path, CONFIG_PATH)
                    break
                except PermissionError:
                    if attempt == 2:
                        raise
                    time.sleep(0.005)
        except Exception:
            if temp_config_path.exists():
                try:
                    temp_config_path.unlink()
                except Exception:
                    pass

    def _on_mouse_enter(self, event=None) -> None:
        """Cancels downward fades and transitions to active opacity."""
        if self._fade_job:
            self.after_cancel(self._fade_job)
            self._fade_job = None
        self._animate_alpha(target=self._alpha_active)

    def _on_mouse_leave(self, event=None) -> None:
        """Verifies true window exit before fading to idle opacity."""
        # Prevent spurious leaves triggered by crossing onto child widgets
        try:
            x, y = self.winfo_pointerxy()
            rx = self.winfo_rootx()
            ry = self.winfo_rooty()
            rw = self.winfo_width()
            rh = self.winfo_height()

            # If the pointer is still inside the bounding box, ignore
            if rx <= x < (rx + rw) and ry <= y < (ry + rh):
                return
        except Exception:
            pass

        if self._fade_job:
            self.after_cancel(self._fade_job)
            self._fade_job = None
        self._animate_alpha(target=self._alpha_idle)

    def _animate_alpha(self, target: float) -> None:
        """Interpolates window alpha toward target without blocking the event pump."""
        delta = target - self._alpha_current
        if abs(delta) <= self._alpha_step:
            self._alpha_current = target
            self.attributes("-alpha", self._alpha_current)
            self._fade_job = None
            return

        direction = 1.0 if delta > 0 else -1.0
        self._alpha_current = round(self._alpha_current + (direction * self._alpha_step), 3)
        self.attributes("-alpha", self._alpha_current)

        self._fade_job = self.after(self._alpha_interval_ms, lambda: self._animate_alpha(target))

    def _build_header_surface(self) -> None:
        self.header = tk.Frame(self, bg="#13171F", height=28)
        self.header.pack(fill=tk.X, side=tk.TOP)

        self.header.bind("<ButtonPress-1>", self._start_drag)
        self.header.bind("<B1-Motion>", self._on_drag)
        self.header.bind("<ButtonRelease-1>", self._on_drag_release)

        title = tk.Label(
            self.header, text="IRON // HUD", fg="#38BDF8", bg="#13171F",
            font=("Consolas", 10, "bold")
        )
        title.pack(side=tk.LEFT, padx=6)
        title.bind("<ButtonPress-1>", self._start_drag)
        title.bind("<B1-Motion>", self._on_drag)
        title.bind("<ButtonRelease-1>", self._on_drag_release)

        # Quick Corner Dock Matrix
        for code, sym in [("TL", "◸"), ("TR", "◹"), ("BL", "◺"), ("BR", "◿")]:
            btn = tk.Button(
                self.header, text=sym, command=lambda c=code: self.snap_dock(c),
                **self._btn_palette()
            )
            btn.pack(side=tk.LEFT, padx=1)

        self.accordion_btn = tk.Button(
            self.header, text="▲", command=self._toggle_accordion, **self._btn_palette()
        )
        self.accordion_btn.pack(side=tk.RIGHT, padx=2)

        close_btn = tk.Button(
            self.header, text="✕", command=self._shutdown, **self._btn_palette(fg="#F43F5E")
        )
        close_btn.pack(side=tk.RIGHT, padx=2)

    def _build_telemetry_surface(self) -> None:
        self.body = tk.Frame(self, bg="#0B0D10", padx=8, pady=6)
        self.body.pack(fill=tk.BOTH, expand=True)

        target_row = tk.Frame(self.body, bg="#0B0D10")
        target_row.pack(fill=tk.X, pady=(0, 4))

        self.target_input = tk.StringVar(value="ALL_SYSTEM")
        entry = tk.Entry(
            target_row, textvariable=self.target_input, bg="#1E293B", fg="#F8FAFC",
            insertbackground="#38BDF8", font=("Consolas", 9), relief=tk.FLAT
        )
        entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 4))
        entry.bind("<Return>", lambda e: self._commit_target())

        for preset in PRESET_PROFILES:
            btn = tk.Button(
                target_row, text=preset, command=lambda p=preset: self._apply_preset(p),
                **{**self._btn_palette(bg="#1E293B"), "padx": 3, "font": ("Consolas", 7, "bold")}
            )
            btn.pack(side=tk.LEFT, padx=1)

        # Micro-Bar Vector Graph Panel
        self.gauge_frame = tk.Frame(self.body, bg="#0B0D10", pady=3)
        self.gauge_frame.pack(fill=tk.X)

        self.gauge_cpu = MicroGauge(self.gauge_frame, label="CPU", unit="%")
        self.gauge_cpu.pack(fill=tk.X, pady=1)

        self.gauge_ram = MicroGauge(self.gauge_frame, label="RAM", unit="%")
        self.gauge_ram.pack(fill=tk.X, pady=1)

        self.gauge_gpu = MicroGauge(self.gauge_frame, label="GPU", unit="%")
        self.gauge_gpu.pack(fill=tk.X, pady=1)

        self.gauge_temp = MicroGauge(self.gauge_frame, label="TEMP", unit="°C")
        self.gauge_temp.pack(fill=tk.X, pady=1)

        # Telemetry Text Labels
        self.lbl_vitals = tk.Label(
            self.body, text="RAM: 0.0/0.0 GB | PF: 0.0 MB",
            fg="#64748B", bg="#0B0D10", font=("Consolas", 8), anchor="w"
        )
        self.lbl_vitals.pack(fill=tk.X, pady=(2, 0))

        self.lbl_top_ram = tk.Label(
            self.body, text="",
            fg="#F59E0B", bg="#0B0D10", font=("Consolas", 7, "bold"), anchor="w"
        )

        # GPU Line + Throttle Readout
        self.lbl_gpu_details = tk.Label(
            self.body, text="VRAM: 0.0/16.0 GB (0%) | 0.0W | THROTTLE: NONE",
            fg="#64748B", bg="#0B0D10", font=("Consolas", 8), anchor="w"
        )
        self.lbl_gpu_details.pack(fill=tk.X)

        # Hook Strip with Dynamic Interactive Kill Button
        hook_row = tk.Frame(self.body, bg="#0B0D10")
        hook_row.pack(fill=tk.X, pady=(2, 0))

        self.lbl_target = tk.Label(
            hook_row, text="HOOK: ALL_SYSTEM [GLOBAL POLLER]",
            fg="#64748B", bg="#0B0D10", font=("Consolas", 8), anchor="w"
        )
        self.lbl_target.pack(side=tk.LEFT, fill=tk.X, expand=True)

        self.btn_kill = tk.Button(
            hook_row, text="[KILL]", command=self._execute_kill_target,
            **self._btn_palette(fg="#F43F5E", bg="#2D1215")
        )
        self.btn_kill.pack(side=tk.RIGHT, padx=2)
        self.btn_kill.pack_forget()

        # Local Hardware Consensus Gate Strip (driven by TriadSupervisor + Potentiometers)
        self.lbl_hw_consensus = tk.Label(
            self.body, text="HW GATE: NOMINAL [A:0 S:0 R:0]",
            fg="#10B981", bg="#0B0D10", font=("Consolas", 8, "bold"), anchor="w"
        )
        self.lbl_hw_consensus.pack(fill=tk.X, pady=(2, 0))

        self.lbl_triad = tk.Label(
            self.body, text=TRIAD_STANDBY_TEXT,
            fg=TRIAD_STANDBY_FG, bg="#0B0D10", font=("Consolas", 8, "bold"),
            justify=tk.LEFT, anchor="w"
        )
        self.lbl_triad.pack(fill=tk.X, pady=(2, 0))

        # Tarpit-Transmuter Live Absorption & Quarantine Tile
        self.tarpit_tile = tk.Frame(
            self.body, bg="#111827", padx=4, pady=3,
            highlightthickness=1, highlightbackground="#1E293B"
        )
        self.tarpit_tile.pack(fill=tk.X, pady=(3, 1))
        self.lbl_tarpit = tk.Label(
            self.tarpit_tile, text=TARPIT_STANDBY_TEXT,
            fg=TARPIT_STANDBY_FG, bg="#111827", font=("Consolas", 8, "bold"),
            justify=tk.LEFT, anchor="w"
        )
        self.lbl_tarpit.pack(fill=tk.X)

        # Cohesion Spartan Pulse Strip
        self.lbl_cohesion = tk.Label(
            self.body, text="COHESION: STANDBY [NO LATTICE]",
            fg="#64748B", bg="#0B0D10", font=("Consolas", 8, "bold"), anchor="w"
        )
        self.lbl_cohesion.pack(fill=tk.X, pady=(1, 0))

        # Secondary GPU Tactical Telemetry Strip (lbl_gpu_radar)
        self.lbl_gpu_radar = tk.Label(
            self.body, text="GPU: STANDBY [AWAITING STREAM]",
            fg="#64748B", bg="#0B0D10", font=("Consolas", 8), anchor="w"
        )
        self.lbl_gpu_radar.pack(fill=tk.X, pady=(1, 0))

    def _build_potentiometer_surface(self) -> None:
        self.dials = tk.Frame(self.body, bg="#0F172A", padx=4, pady=4)
        self.dials.pack(fill=tk.X, pady=(6, 0))

        dial_hdr = tk.Frame(self.dials, bg="#0F172A")
        dial_hdr.pack(fill=tk.X, pady=(0, 2))

        tk.Label(
            dial_hdr, text="TUNING // POTENTIOMETERS", fg="#94A3B8", bg="#0F172A",
            font=("Consolas", 7, "bold"), anchor="w"
        ).pack(side=tk.LEFT)

        self.btn_reset_dials = tk.Button(
            dial_hdr, text="[RESET]", command=self.reset_potentiometers,
            **{**self._btn_palette(fg="#38BDF8", bg="#1E293B"), "font": ("Consolas", 7, "bold"), "padx": 3}
        )
        self.btn_reset_dials.pack(side=tk.RIGHT)

        self.lbl_ceilings = tk.Label(
            self.dials,
            text=format_ceiling_readout(self.core.architect_dial, self.core.shadowsmith_dial),
            fg="#38BDF8", bg="#0F172A", font=("Consolas", 7), anchor="w"
        )
        self.lbl_ceilings.pack(fill=tk.X, pady=(0, 2))

        self.scale_arch = self._create_dial(
            "ARCHITECT", 0.2, 2.0, 1.0, 0.1,
            self._on_architect_dial
        )
        self.scale_shad = self._create_dial(
            "SHADOWSMITH", 0.2, 2.0, 1.0, 0.1,
            self._on_shadowsmith_dial
        )
        self.scale_cad = self._create_dial(
            "CADENCE (ms)", 100, 2000, 500, 100,
            self._on_cadence_dial
        )
        self.scale_alpha = self._create_dial(
            "IDLE ALPHA", 0.15, 0.95, 0.35, 0.05,
            self._on_idle_alpha_dial
        )

    def _create_dial(self, label: str, min_v: float, max_v: float, def_v: float, res: float, cb) -> tk.Scale:
        row = tk.Frame(self.dials, bg="#0F172A")
        row.pack(fill=tk.X, pady=1)
        lbl = tk.Label(
            row, text=f"{label}:", fg="#94A3B8", bg="#0F172A",
            font=("Consolas", 7), width=13, anchor="w"
        )
        lbl.pack(side=tk.LEFT)
        scale = tk.Scale(
            row, from_=min_v, to=max_v, resolution=res, orient=tk.HORIZONTAL,
            bg="#0F172A", fg="#F8FAFC", highlightthickness=0, bd=0, activebackground="#38BDF8",
            troughcolor="#1E293B", length=140, showvalue=True, command=cb, font=("Consolas", 7)
        )
        scale.set(def_v)
        scale.bind("<ButtonRelease-1>", lambda _e: self._save_dock_position())
        scale.pack(side=tk.RIGHT)
        return scale

    def _refresh_ceiling_readout(self) -> None:
        lbl = self.__dict__.get("lbl_ceilings")
        core = self.__dict__.get("core")
        if lbl is not None and core is not None:
            lbl.configure(
                text=format_ceiling_readout(
                    getattr(core, "architect_dial", 1.0),
                    getattr(core, "shadowsmith_dial", 1.0),
                )
            )

    def _on_architect_dial(self, val: Any) -> None:
        self.core.architect_dial = max(0.2, min(2.0, round(float(val), 2)))
        self._refresh_ceiling_readout()

    def _on_shadowsmith_dial(self, val: Any) -> None:
        self.core.shadowsmith_dial = max(0.2, min(2.0, round(float(val), 2)))
        self._refresh_ceiling_readout()

    def _on_cadence_dial(self, val: Any) -> None:
        self.core.cadence_ms = max(100, min(2000, int(float(val))))

    def _on_idle_alpha_dial(self, val: Any) -> None:
        clamped = max(0.15, min(0.95, round(float(val), 2)))
        self._alpha_idle = clamped
        # Apply immediately when pointer is outside the HUD bounding box
        try:
            x, y = self.winfo_pointerxy()
            rx, ry = self.winfo_rootx(), self.winfo_rooty()
            rw, rh = self.winfo_width(), self.winfo_height()
            inside = (rx <= x < (rx + rw)) and (ry <= y < (ry + rh))
            if not inside:
                self._alpha_current = clamped
                self.attributes("-alpha", clamped)
        except Exception:
            pass

    def reset_potentiometers(self) -> None:
        """Restores Architect, Shadowsmith, Cadence, and Idle Alpha potentiometers to baseline."""
        self.core.architect_dial = 1.0
        self.core.shadowsmith_dial = 1.0
        self.core.cadence_ms = 500
        self._alpha_idle = 0.35

        if "scale_arch" in self.__dict__:
            self.scale_arch.set(1.0)
        if "scale_shad" in self.__dict__:
            self.scale_shad.set(1.0)
        if "scale_cad" in self.__dict__:
            self.scale_cad.set(500)
        if "scale_alpha" in self.__dict__:
            self.scale_alpha.set(0.35)

        self._refresh_ceiling_readout()
        self._save_dock_position()

    def _btn_palette(self, fg: str = "#94A3B8", bg: str = "#13171F") -> Dict[str, Any]:
        return {
            "fg": fg, "bg": bg, "relief": tk.FLAT, "bd": 0, "font": ("Consolas", 8, "bold"),
            "activebackground": "#1E293B", "activeforeground": "#F8FAFC", "padx": 4, "pady": 0
        }

    # --- Magnetic Kinematics ---

    def _start_drag(self, event) -> None:
        self.drag_start_x = event.x
        self.drag_start_y = event.y

    def _on_drag(self, event) -> None:
        curr_x = self.winfo_x() + (event.x - self.drag_start_x)
        curr_y = self.winfo_y() + (event.y - self.drag_start_y)
        w = self.winfo_width()
        h = self.winfo_height()

        # Multi-Monitor Work Area Boundary Detection
        all_monitors = get_all_monitors_workareas()
        snap_x = curr_x
        snap_y = curr_y

        hwnd = self._get_hwnd()
        left, top, right, bottom = get_active_monitor_workarea(hwnd)

        # Check nearest edge across all physical display workareas
        for (m_left, m_top, m_right, m_bottom) in (all_monitors if all_monitors else [(left, top, right, bottom)]):
            if m_top - h <= curr_y <= m_bottom:
                if abs(curr_x - m_left) < self.snap_threshold:
                    snap_x = m_left
                elif abs((curr_x + w) - m_right) < self.snap_threshold:
                    snap_x = m_right - w

            if m_left - w <= curr_x <= m_right:
                if abs(curr_y - m_top) < self.snap_threshold:
                    snap_y = m_top
                elif abs((curr_y + h) - m_bottom) < self.snap_threshold:
                    snap_y = m_bottom - h

        self.geometry(f"+{snap_x}+{snap_y}")

    def _on_drag_release(self, event=None) -> None:
        """Triggered upon completing a drag motion, persists window coordinates."""
        self._drag_data = {"x": 0, "y": 0}
        self._save_dock_position()

    def snap_dock(self, corner: str) -> None:
        self.update_idletasks()
        w = max(self.winfo_width(), 320)
        h = max(self.winfo_height(), self.winfo_reqheight(), 310) if not self.is_collapsed else 28

        hwnd = self._get_hwnd()
        left, top, right, bottom = get_active_monitor_workarea(hwnd)

        if corner == "TL":
            x, y = left, top
        elif corner == "TR":
            x, y = right - w, top
        elif corner == "BL":
            x, y = left, bottom - h
        elif corner == "BR":
            x, y = right - w, bottom - h
        else:
            return

        self.geometry(f"{w}x{h}+{x}+{y}")
        self._save_dock_position()

    # --- Interactions & State Modification ---

    def _toggle_accordion(self) -> None:
        if not self.is_collapsed:
            self.body.pack_forget()
            self.geometry(f"{self.winfo_width()}x28")
            self.accordion_btn.configure(text="▼")
            self.is_collapsed = True
        else:
            self.body.pack(fill=tk.BOTH, expand=True)
            self.update_idletasks()
            h = max(self.winfo_reqheight(), 310)
            self.geometry(f"{self.winfo_width()}x{h}")
            self.accordion_btn.configure(text="▲")
            self.is_collapsed = False

    def _apply_preset(self, preset: str) -> None:
        profile = PRESET_PROFILES.get(preset, PRESET_PROFILES["SYS"])
        target = str(profile["target"])
        arch = float(profile["architect"])
        shad = float(profile["shadowsmith"])
        cad = int(profile["cadence_ms"])

        if "target_input" in self.__dict__:
            self.target_input.set(target)
        self.core.target_name = target
        self.core.architect_dial = arch
        self.core.shadowsmith_dial = shad
        self.core.cadence_ms = cad

        if "scale_arch" in self.__dict__:
            self.scale_arch.set(arch)
        if "scale_shad" in self.__dict__:
            self.scale_shad.set(shad)
        if "scale_cad" in self.__dict__:
            self.scale_cad.set(cad)

        self._refresh_ceiling_readout()
        self._save_dock_position()

    def _commit_target(self) -> None:
        val = self.target_input.get().strip()
        self.core.target_name = val if val else "ALL_SYSTEM"
        self._save_dock_position()

    def _execute_kill_target(self) -> None:
        target = self.core.target_name
        if target != "ALL_SYSTEM":
            res = terminate_target_processes(target)
            if res.get("success", False):
                self.lbl_target.configure(text=f"TERMINATED {res['count']}x {target}", fg="#F43F5E")
            else:
                self.lbl_target.configure(text=f"FAILED TO KILL {target}", fg="#F43F5E")

    def toggle_visibility(self) -> None:
        """Toggle HUD window visibility on/off without terminating process state."""
        if self.is_visible:
            if self._fade_job:
                self.after_cancel(self._fade_job)
                self._fade_job = None
            self.withdraw()
            self.is_visible = False
        else:
            self.deiconify()
            self.attributes("-topmost", True)
            self._configure_taskbar_presence()
            self.is_visible = True
            self._on_mouse_enter()

    def _hotkey_listener_loop(self) -> None:
        """Low-level Win32 RegisterHotKey loop monitoring Alt + ` (grave/tilde) globally."""
        MOD_ALT = 0x0001
        MOD_NOREPEAT = 0x4000
        VK_OEM_3 = 0xC0  # Grave / Tilde key (`)
        HOTKEY_ID = 0x1F01
        WM_HOTKEY = 0x0312

        try:
            self._hotkey_thread_id = int(ctypes.windll.kernel32.GetCurrentThreadId())
        except Exception:
            self._hotkey_thread_id = 0

        if not ctypes.windll.user32.RegisterHotKey(
            None, HOTKEY_ID, MOD_ALT | MOD_NOREPEAT, VK_OEM_3
        ):
            # Fallback attempt without MOD_NOREPEAT for legacy platforms
            ctypes.windll.user32.RegisterHotKey(None, HOTKEY_ID, MOD_ALT, VK_OEM_3)

        msg = wintypes.MSG()
        while self.active:
            ret = ctypes.windll.user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
            if ret <= 0:
                break
            if msg.message == WM_HOTKEY and msg.wParam == HOTKEY_ID:
                self._on_hotkey_received()
            ctypes.windll.user32.TranslateMessage(ctypes.byref(msg))
            ctypes.windll.user32.DispatchMessageW(ctypes.byref(msg))

        ctypes.windll.user32.UnregisterHotKey(None, HOTKEY_ID)

    def _init_hotkey_state(self) -> None:
        self._last_toggle_ts = 0.0
        self._toggle_debounce_sec = 0.120  # 120ms lockout window

    def _on_hotkey_received(self) -> None:
        """Filters incoming raw messages prior to dispatching UI state changes."""
        now = time.monotonic()
        if (now - self._last_toggle_ts) < self._toggle_debounce_sec:
            return  # Drop rapid mechanical or synthetic bounce

        self._last_toggle_ts = now
        self.after_idle(self.toggle_visibility)

    def detach_tcip_ring(self) -> None:
        ring = getattr(self, "tcip_ring", None)
        self.tcip_ring = None
        if ring is not None:
            try:
                ring.close(unlink=False)
            except Exception:
                pass

    def _read_tcip_ring_frame(self) -> TcipFrame | None:
        """Reads latest 32-byte TCIP frame read-only without pinning Windows handles."""
        attached = getattr(self, "tcip_ring", None)
        if attached is not None:
            try:
                frame = attached.read_latest()
                self.last_tcip_frame = frame
                return frame
            except (FileNotFoundError, RuntimeError, BufferError, OSError, ValueError):
                self.detach_tcip_ring()
                self.last_tcip_frame = None
                return None

        ring: SharedMemoryRing | None = None
        ring_name = getattr(self, "tcip_ring_name", TCIP_RING_NAME)
        try:
            ring = SharedMemoryRing(name=ring_name, create=False)
            frame = ring.read_latest()
            self.last_tcip_frame = frame
            return frame
        except (FileNotFoundError, RuntimeError, BufferError, OSError, ValueError):
            self.last_tcip_frame = None
            return None
        finally:
            if ring is not None:
                try:
                    ring.close(unlink=False)
                except Exception:
                    pass

    def render_tcip_triad(self, frame: Mapping[str, Any] | None) -> None:
        text, fg = format_tcip_triad_readout(frame)
        self.lbl_triad.configure(text=text, fg=fg)
        if not getattr(self, "is_collapsed", False):
            try:
                self.update_idletasks()
                req_h = max(self.winfo_reqheight(), 310)
                cur_w = max(self.winfo_width(), 320)
                if self.winfo_height() > 1 and self.winfo_height() < req_h:
                    self.geometry(f"{cur_w}x{req_h}")
            except Exception:
                pass

    def poll_tcip_ring(self) -> TcipFrame | None:
        frame = self._read_tcip_ring_frame()
        self.render_tcip_triad(frame)
        return frame

    def _read_tarpit_transmuter_pulses(
        self,
    ) -> Tuple[Dict[str, Any] | None, Dict[str, Any] | None]:
        """Reads tarpit_pulse.json and transmuter_pulse.json off-UI-thread via FILE_SHARE_DELETE."""
        t_path = self.__dict__.get("tarpit_pulse_path", TARPIT_PULSE_FILE)
        x_path = self.__dict__.get("transmuter_pulse_path", TRANSMUTER_PULSE_FILE)
        pulses = (read_shared_json_pulse(t_path), read_shared_json_pulse(x_path))
        self.last_tarpit_pulses = pulses
        return pulses

    def render_tarpit_telemetry(
        self,
        pulses: Tuple[Mapping[str, Any] | None, Mapping[str, Any] | None] | None,
    ) -> None:
        lbl = self.__dict__.get("lbl_tarpit")
        if lbl is None:
            return
        t_data, x_data = pulses if pulses is not None else (None, None)
        text, fg = format_tarpit_transmuter_readout(t_data, x_data)
        lbl.configure(text=text, fg=fg)
        tile = self.__dict__.get("tarpit_tile")
        if tile is not None:
            border = "#1E293B" if fg == TARPIT_STANDBY_FG else fg
            try:
                tile.configure(highlightbackground=border)
            except Exception:
                pass
        if not self.__dict__.get("is_collapsed", False):
            try:
                self.update_idletasks()
                req_h = max(self.winfo_reqheight(), 310)
                cur_w = max(self.winfo_width(), 320)
                if self.winfo_height() > 1 and self.winfo_height() < req_h:
                    self.geometry(f"{cur_w}x{req_h}")
            except Exception:
                pass

    def poll_tarpit_telemetry(
        self,
    ) -> Tuple[Dict[str, Any] | None, Dict[str, Any] | None]:
        pulses = self._read_tarpit_transmuter_pulses()
        self.render_tarpit_telemetry(pulses)
        return pulses

    def _teardown_resources(self) -> None:
        """Flushes config, unblocks Win32 hotkey loop, and closes shared memory & NVML handles."""
        self.active = False
        self._save_dock_position()
        tid = getattr(self, "_hotkey_thread_id", 0)
        if sys.platform == "win32" and tid:
            try:
                WM_QUIT = 0x0012
                ctypes.windll.user32.PostThreadMessageW(tid, WM_QUIT, 0, 0)
            except Exception:
                pass
        self.detach_tcip_ring()
        if hasattr(self, "spartan_reader") and self.spartan_reader:
            self.spartan_reader.close()
        core = self.__dict__.get("core")
        if core is not None and hasattr(core, "shutdown"):
            try:
                core.shutdown()
            except Exception:
                pass

    def _on_close(self) -> None:
        self._teardown_resources()
        self.destroy()

    def _shutdown(self) -> None:
        self._teardown_resources()
        self.destroy()
        sys.exit(0)

    # --- Thread-Safe Event Dispatch ---

    def _background_poller(self) -> None:
        while self.active:
            metrics = self.core.sample_telemetry()
            metrics["tcip_frame"] = self._read_tcip_ring_frame()
            metrics["tarpit_pulses"] = self._read_tarpit_transmuter_pulses()
            # Queue to Tkinter event loop without starving the input pump
            self.after_idle(self._apply_metrics_render, metrics)
            time.sleep(self.core.cadence_ms / 1000.0)

    def _apply_metrics_render(self, metrics: Dict[str, Any]) -> None:
        if not self.active:
            return

        cpu = metrics["system_cpu"]
        ram = metrics["system_ram"]
        gpu = metrics.get("gpu", {})

        # 1. Update Micro-Bar Vector Instruments
        self.gauge_cpu.set_value(cpu, max_val=100.0)
        self.gauge_ram.set_value(ram["ram_pct"], max_val=100.0)

        # GPU + Throttle Rendering
        if gpu.get("available", False):
            self.gauge_gpu.set_value(float(gpu["gpu_util_pct"]), max_val=100.0)
            self.gauge_temp.set_value(float(gpu["temp_c"]), max_val=100.0, custom_text=f"{gpu['temp_c']}°C")
            
            flags = gpu.get("throttle_flags", [])
            throttle_str = " | ".join(flags) if flags else "NONE"
            throttle_color = "#F43F5E" if any(f in flags for f in ["THERMAL", "PWR_CAP", "HW_SLOW"]) else "#64748B"

            self.lbl_gpu_details.configure(
                text=f"VRAM: {gpu['vram_used_mb']/1024:.1f}/{gpu['vram_total_mb']/1024:.1f}GB ({gpu['vram_pct']:.0f}%) | {gpu['power_w']}W | THROT: {throttle_str}",
                fg=throttle_color
            )
        else:
            self.gauge_gpu.set_value(0.0, custom_text="OFF")
            self.gauge_temp.set_value(0.0, custom_text="OFF")
            self.lbl_gpu_details.configure(text="GPU: NVML UNATTACHED", fg="#64748B")

        # 2. Update Text Readouts
        self.lbl_vitals.configure(
            text=f"RAM: {ram['ram_used_mb']/1024:.1f}/{ram['ram_total_mb']/1024:.1f}GB | PF: {ram['pf_used_mb']:.0f}MB"
        )

        # Conditional Top Memory Consumers Strip (active only when RAM >= 65%)
        lbl_top_ram = self.__dict__.get("lbl_top_ram")
        if lbl_top_ram is not None:
            top_txt = format_top_memory_readout(metrics.get("top_memory_consumers"))
            if top_txt:
                lbl_top_ram.configure(text=top_txt)
                if not lbl_top_ram.winfo_ismapped():
                    lbl_top_ram.pack(fill=tk.X, after=self.lbl_vitals)
            elif lbl_top_ram.winfo_ismapped():
                lbl_top_ram.pack_forget()

        # Local Hardware Consensus Gate Readout
        lbl_hw = self.__dict__.get("lbl_hw_consensus")
        if lbl_hw is not None:
            hw_txt, hw_fg = format_hw_consensus_readout(
                metrics.get("verdict"), metrics.get("votes")
            )
            lbl_hw.configure(text=hw_txt, fg=hw_fg)

        # Interactive Target Strip + Kill Button Trigger
        tgt = metrics.get("target", {})
        if tgt.get("found", False):
            ws_mb = tgt.get("working_set_mb", 0.0)
            priv_mb = tgt.get("private_bytes_mb")
            mem_tag = (
                f"WS:{ws_mb:.0f}MB PRIV:{priv_mb:.0f}MB"
                if priv_mb is not None
                else f"WS: {ws_mb}MB"
            )
            self.lbl_target.configure(
                text=f"HOOK: {tgt['exe_name']} [{tgt['matched_instances']}x] {mem_tag}",
                fg="#38BDF8"
            )
            self.btn_kill.pack(side=tk.RIGHT, padx=2)
        elif self.core.target_name == "ALL_SYSTEM":
            self.lbl_target.configure(text="HOOK: ALL_SYSTEM [GLOBAL POLLER]", fg="#64748B")
            self.btn_kill.pack_forget()
        else:
            self.lbl_target.configure(text=f"HOOK: {self.core.target_name} [NOT DETECTED]", fg="#F59E0B")
            self.btn_kill.pack_forget()

        # Triad TCIP SharedMemoryRing Status Readout
        if "tcip_frame" in metrics:
            self.render_tcip_triad(metrics["tcip_frame"])
        else:
            self.poll_tcip_ring()

        # Tarpit-Transmuter Telemetry Tile Readout
        if "tarpit_pulses" in metrics:
            self.render_tarpit_telemetry(metrics["tarpit_pulses"])
        elif self.__dict__.get("lbl_tarpit") is not None:
            self.poll_tarpit_telemetry()

        # 3. Read Spartan Shared Memory IPC Page via Win32 Ctypes Reader
        self._poll_spartan_ipc()

    def _poll_spartan_ipc(self) -> None:
        """Reads 64-byte IPC block via zero-syscall Win32 kernel-mapped reader."""
        frame = self.spartan_reader.read_telemetry()
        if not frame:
            if self.last_valid_frame:
                delta_sec = (time.time_ns() - self.last_valid_frame["timestamp_ns"]) / 1e9
                if delta_sec > 3.0:
                    self.lbl_cohesion.configure(text="COHESION: [STALE // TELEMETRY HOLD]", fg="#FF3D00")
                    self.lbl_gpu_radar.configure(text="GPU: [OFFLINE // TELEMETRY HOLD]", fg="#FF3D00")
            return

        self.last_valid_frame = frame
        state = frame["state_enum"]
        charge = frame["charge_pct"]
        lat = frame["lattice_integrity"]
        throt = frame["throttle_delay"]
        cyc = frame["cycle_count"]

        gpu_temp = frame.get("gpu_temp_c", 0.0)
        gpu_power = frame.get("gpu_power_w", 0.0)
        vram_mb = frame.get("gpu_vram_used_mb", 0.0)
        vram_pct = frame.get("gpu_vram_pct", 0.0)
        gpu_util = frame.get("gpu_util_pct", 0.0)
        clock_mhz = frame.get("gpu_clock_mhz", 0)

        # 1. Primary Cohesion Strip (lbl_cohesion)
        if state == 2:  # ONE_MIND
            throt_tag = f" [THROT {throt:.1f}s]" if throt > 0.0 else ""
            badge_text = f"COHESION: [LATTICE {lat:.2f} // FUSED] CYC #{int(cyc)}{throt_tag}"
            badge_color = "#00E5FF" if throt == 0.0 else "#FFB300"
        elif state == 1:  # CHARGING
            badge_text = f"COHESION: CHARGING [{charge:5.1f}%] INT: {lat:.2f}"
            badge_color = "#FFB300"
        elif state == 0:  # DIALECTIC
            badge_text = "COHESION: DIALECTIC [SPLIT-HAND CALIBRATION]"
            badge_color = "#FFB300"
        else:
            badge_text = "COHESION: UNKNOWN BASELINE"
            badge_color = "#FF3D00"

        self.lbl_cohesion.configure(text=badge_text, fg=badge_color)

        # 2. Secondary GPU Tactical Radar Strip (lbl_gpu_radar)
        if gpu_temp < 65.0:
            col_gpu = "#00E5FF"
        elif gpu_temp < 75.0:
            col_gpu = "#FFB300"
        else:
            col_gpu = "#FF3D00"

        txt_gpu = (
            f"GPU: {gpu_temp:4.1f}°C ({gpu_power:4.1f}W) | "
            f"UTIL: {gpu_util:4.1f}% ({clock_mhz}MHz) | "
            f"VRAM: {vram_mb:6.1f}MB ({vram_pct:4.1f}%)"
        )
        self.lbl_gpu_radar.configure(text=txt_gpu, fg=col_gpu)


def main() -> int:
    mutex_handle = acquire_single_instance_mutex()
    if mutex_handle is None:
        return 0
    try:
        supervisor = TriadSupervisor()
        hud = SnappableIronHUD(supervisor)
        hud.mainloop()
        return 0
    finally:
        release_single_instance_mutex(mutex_handle)


if __name__ == "__main__":
    sys.exit(main())
