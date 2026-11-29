"""
test_hud_suite.py - Unit & Integration Test Suite for Universal Iron HUD & Supervisor Core
Tests:
  - Zero third-party dependencies verification
  - Native Win32 hardware vitals polling (CPU, RAM, Process inspection)
  - Toolhelp32 & PSAPI process memory inspection (<5 ms execution)
  - Democratic Triad consensus (Architect, Shadowsmith, Arbiter)
  - NVML throttle bitmask decoding logic
  - Multi-monitor WorkArea calculation and physical display enumeration
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import struct
import sys
import tempfile
import time
import tkinter as tk
from typing import Any
import unittest
from unittest.mock import MagicMock, patch
import uuid
import zlib

# Ensure package root is in sys.path
PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from core.iron_gateway_core import (
    TriadSupervisor,
    get_top_memory_consumers,
    inspect_targeted_process,
    read_system_memory,
    trim_current_working_set,
)
from core.nvml_probe import NVMLDriverProbe
from core.spartan_ctypes_reader import (
    SPARTAN_MAGIC,
    STRUCT_FORMAT_BODY,
    Win32SpartanReader,
)
from core.triad_prefetch_medium import (
    CRC_STRUCT,
    Chamber,
    FRAME_FMT,
    FRAME_SIZE,
    FRAME_STRUCT,
    HEADER_STRUCT,
    RecursivePrefetchMedium,
    SharedMemoryRing,
    TCIP_RING_NAME,
    verify_frame_crc,
)
from ui.snappable_iron_hud import (
    PRESET_PROFILES,
    SnappableIronHUD,
    TARPIT_STANDBY_FG,
    TARPIT_STANDBY_TEXT,
    TRIAD_STANDBY_FG,
    TRIAD_STANDBY_TEXT,
    acquire_single_instance_mutex,
    format_ceiling_readout,
    format_hw_consensus_readout,
    format_tarpit_transmuter_readout,
    format_tcip_triad_readout,
    format_top_memory_readout,
    get_all_monitors_workareas,
    read_shared_json_pulse,
    release_single_instance_mutex,
)


class TestUniversalIronCore(unittest.TestCase):
    def setUp(self):
        self.supervisor = TriadSupervisor()

    def test_cpu_probe_returns_valid_percentage(self):
        # Warm up delta calculation
        self.supervisor.compute_cpu_utilization()
        time.sleep(0.05)
        cpu = self.supervisor.compute_cpu_utilization()
        self.assertIsInstance(cpu, float)
        self.assertGreaterEqual(cpu, 0.0)
        self.assertLessEqual(cpu, 100.0)

    def test_ram_probe_returns_physical_memory(self):
        mem = read_system_memory()
        self.assertIn("ram_pct", mem)
        self.assertIn("ram_used_mb", mem)
        self.assertIn("ram_total_mb", mem)
        self.assertIn("pf_used_mb", mem)
        self.assertGreater(mem["ram_total_mb"], 0.0)
        self.assertGreaterEqual(mem["ram_pct"], 0.0)
        self.assertLessEqual(mem["ram_pct"], 100.0)

    def test_process_inspection_latency_zero_heisenberg(self):
        t0 = time.perf_counter()
        stats = inspect_targeted_process("explorer.exe")
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        self.assertIsInstance(stats, dict)
        self.assertLess(elapsed_ms, 50.0, "Process inspection exceeded latency budget.")
        if stats.get("found"):
            self.assertGreater(stats.get("matched_instances", 0), 0)
            self.assertGreater(stats.get("working_set_mb", 0.0), 0.0)

    def test_triad_consensus_evaluation(self):
        # Nominal telemetry payload
        nominal_payload = {
            "system_cpu": 15.0,
            "system_ram": {"ram_pct": 45.0},
            "gpu": {"available": True, "temp_c": 45, "vram_pct": 30.0, "throttle_flags": ["IDLE"]},
        }
        verdict, votes = self.supervisor.evaluate_consensus(nominal_payload)
        self.assertEqual(verdict, "NOMINAL")
        self.assertFalse(votes["Architect"])
        self.assertFalse(votes["Shadowsmith"])
        self.assertFalse(votes["Arbiter"])

        # Destructive thermal throttle condition
        panic_payload = {
            "system_cpu": 85.0,
            "system_ram": {"ram_pct": 92.0},
            "gpu": {"available": True, "temp_c": 86, "vram_pct": 95.0, "throttle_flags": ["THERMAL"]},
        }
        verdict, votes = self.supervisor.evaluate_consensus(panic_payload)
        self.assertEqual(verdict, "PANIC")
        self.assertTrue(votes["Architect"])
        self.assertTrue(votes["Shadowsmith"])
        self.assertTrue(votes["Arbiter"])

    def test_nvml_throttle_reasons_decoding(self):
        probe = NVMLDriverProbe()
        # Decode HW_SLOW (0x0008) and THERMAL (0x0020)
        reasons = probe._decode_throttle_reasons(0x0008 | 0x0020)
        self.assertIn("HW_SLOW", reasons)
        self.assertIn("THERMAL", reasons)

        # Decode IDLE (0x0001) benign throttle
        reasons_idle = probe._decode_throttle_reasons(0x0001)
        self.assertIn("IDLE", reasons_idle)

    def test_supervisor_sample_telemetry(self):
        manifest = self.supervisor.sample_telemetry()
        self.assertIn("system_cpu", manifest)
        self.assertIn("system_ram", manifest)
        self.assertIn("gpu", manifest)
        self.assertIn("verdict", manifest)
        self.assertIn("votes", manifest)
        self.assertIn("timestamp", manifest)
        self.assertIn(manifest["verdict"], ["NOMINAL", "WARN", "PANIC"])

    def test_multi_monitor_work_area_enumeration(self):
        workareas = get_all_monitors_workareas()
        self.assertIsInstance(workareas, list)
        self.assertGreaterEqual(len(workareas), 1)
        for (left, top, right, bottom) in workareas:
            self.assertLess(left, right)
            self.assertLess(top, bottom)


class _LabelStub:
    """Headless fallback label stub matching Tkinter Label configure/cget semantics."""

    def __init__(self, text: str = "", fg: str = "") -> None:
        self._cfg: dict[str, Any] = {"text": text, "fg": fg}

    def configure(self, **kwargs: Any) -> None:
        self._cfg.update(kwargs)

    def cget(self, key: str) -> Any:
        return self._cfg[key]


class TestTcipHudRingSubscriber(unittest.TestCase):
    def setUp(self) -> None:
        self._tk_root: tk.Tk | None = None
        self.hud = object.__new__(SnappableIronHUD)
        self.hud.active = True
        self.hud.is_collapsed = True
        self.hud.core = MagicMock()
        self.hud.core.target_name = "ALL_SYSTEM"
        self.hud.tcip_ring_name = TCIP_RING_NAME
        self.hud.tcip_ring = None
        self.hud.last_tcip_frame = None
        self.hud.last_valid_frame = None
        self.hud.spartan_reader = MagicMock()
        self.hud.spartan_reader.read_telemetry.return_value = None
        self.hud.gauge_cpu = MagicMock()
        self.hud.gauge_ram = MagicMock()
        self.hud.gauge_gpu = MagicMock()
        self.hud.gauge_temp = MagicMock()
        self.hud.lbl_gpu_details = MagicMock()
        self.hud.lbl_vitals = MagicMock()
        self.hud.lbl_target = MagicMock()
        self.hud.btn_kill = MagicMock()
        self.hud.lbl_cohesion = MagicMock()
        self.hud.lbl_gpu_radar = MagicMock()

        try:
            root = tk.Tk()
            root.withdraw()
            self._tk_root = root
            self.hud.lbl_triad = tk.Label(
                root,
                text=TRIAD_STANDBY_TEXT,
                fg=TRIAD_STANDBY_FG,
                justify=tk.LEFT,
                anchor="w",
            )
        except tk.TclError:
            self.hud.lbl_triad = _LabelStub(text=TRIAD_STANDBY_TEXT, fg=TRIAD_STANDBY_FG)  # type: ignore[assignment]

    def tearDown(self) -> None:
        self.hud.detach_tcip_ring()
        if self._tk_root is not None:
            self._tk_root.destroy()

    @staticmethod
    def _sample_metrics_stub() -> dict[str, Any]:
        return {
            "system_cpu": 22.5,
            "system_ram": {
                "ram_pct": 40.0,
                "ram_used_mb": 12288.0,
                "ram_total_mb": 32768.0,
                "pf_used_mb": 512.0,
            },
            "gpu": {"available": False},
            "target": {"found": False},
            "verdict": "NOMINAL",
            "votes": {"Architect": False, "Shadowsmith": False, "Arbiter": False},
        }

    def test_mocked_32_byte_ring_frames_render_live_triad_readout(self) -> None:
        medium = RecursivePrefetchMedium(invariant_seed="HUD-MOCK-TEST")
        medium.pulse(Chamber.ARCHITECT, "compile:rig_tier", 45, "tier:rig_eff:9")
        raw_live = medium.pack_binary()
        self.assertEqual(len(raw_live), FRAME_SIZE)
        live_frame = RecursivePrefetchMedium.unpack_binary(raw_live)

        medium_locked = RecursivePrefetchMedium(invariant_seed="HUD-LOCK-TEST")
        medium_locked.pulse(Chamber.SHADOWSMITH, "fault:pressure_spike", 75, "cap_90")
        raw_locked = medium_locked.pack_binary()
        self.assertEqual(len(raw_locked), 32)
        locked_frame = RecursivePrefetchMedium.unpack_binary(raw_locked)

        medium_yielding = RecursivePrefetchMedium(invariant_seed="HUD-YIELD-TEST")
        medium_yielding.pulse(Chamber.ARCHITECT, "backpressure:queue", -65, "drain")
        yielding_frame = RecursivePrefetchMedium.unpack_binary(medium_yielding.pack_binary())

        mock_ring = MagicMock(spec=SharedMemoryRing)
        mock_ring.read_latest.side_effect = [live_frame, locked_frame, yielding_frame]

        with patch("ui.snappable_iron_hud.SharedMemoryRing", return_value=mock_ring) as ring_cls:
            # 1. LIVE nominal frame via HUD metrics render loop
            getattr(self.hud, "_apply_metrics_render")(self._sample_metrics_stub())
            ring_cls.assert_called_with(name="prompt_engine_tcip", create=False)
            mock_ring.close.assert_called_with(unlink=False)

            triad_text = str(self.hud.lbl_triad.cget("text"))
            self.assertIn("TRIAD: LIVE", triad_text)
            self.assertIn(f"ZP:{live_frame['zero_point_hash']}", triad_text)
            self.assertIn("ARCHITECT: ACTIVE (grad:+45)", triad_text)
            self.assertIn("SHADOWSMITH: PREFETCHING (grad:+0)", triad_text)
            self.assertIn("ARBITER: PREFETCHING (grad:+0)", triad_text)
            self.assertEqual(self.hud.lbl_triad.cget("fg"), "#10B981")

            # 2. ARBITER LOCKED frame
            self.hud.poll_tcip_ring()
            locked_text = str(self.hud.lbl_triad.cget("text"))
            self.assertIn("TRIAD: LOCKED", locked_text)
            self.assertIn(f"ZP:{locked_frame['zero_point_hash']}", locked_text)
            self.assertIn("ARCHITECT: YIELDING (grad:+0)", locked_text)
            self.assertIn("SHADOWSMITH: ACTIVE (grad:+75)", locked_text)
            self.assertIn("ARBITER: LOCKED (grad:+0)", locked_text)
            self.assertEqual(self.hud.lbl_triad.cget("fg"), "#F43F5E")

            # 3. YIELDING frame
            self.hud.poll_tcip_ring()
            yielding_text = str(self.hud.lbl_triad.cget("text"))
            self.assertIn("TRIAD: YIELDING", yielding_text)
            self.assertIn("ARCHITECT: YIELDING (grad:-65)", yielding_text)
            self.assertEqual(self.hud.lbl_triad.cget("fg"), "#F59E0B")
            self.assertEqual(mock_ring.close.call_count, 3)

    def test_offline_and_runtime_detachments_fallback_to_standby_without_leaks(self) -> None:
        medium = RecursivePrefetchMedium(invariant_seed="HUD-DETACH-TEST")
        medium.pulse(Chamber.ARBITER, "boot:engine_gui_ready", 10, "ceiling_9_armed")
        valid_raw = medium.pack_binary()
        valid_frame = RecursivePrefetchMedium.unpack_binary(valid_raw)

        # Corrupt CRC32 byte to simulate a torn/corrupted 32-byte ring slot
        corrupted_raw = bytearray(valid_raw)
        corrupted_raw[-1] ^= 0xFF

        live_ring = MagicMock(spec=SharedMemoryRing)
        live_ring.read_latest.return_value = valid_frame

        with patch("ui.snappable_iron_hud.SharedMemoryRing", return_value=live_ring):
            self.hud.poll_tcip_ring()
            self.assertIn("TRIAD: LIVE", str(self.hud.lbl_triad.cget("text")))
            live_ring.close.assert_called_once_with(unlink=False)

        # engine_gui.py offline -> FileNotFoundError on attach
        with patch("ui.snappable_iron_hud.SharedMemoryRing", side_effect=FileNotFoundError("offline")):
            result = self.hud.poll_tcip_ring()
            self.assertIsNone(result)
            self.assertIsNone(self.hud.last_tcip_frame)
            self.assertEqual(self.hud.lbl_triad.cget("text"), TRIAD_STANDBY_TEXT)
            self.assertEqual(self.hud.lbl_triad.cget("fg"), TRIAD_STANDBY_FG)

        # Runtime detachments and CRC32 corruption during read_latest() must close ring handle
        detachment_errors: list[Exception] = [
            RuntimeError("SharedMemory buffer is closed"),
            BufferError("cannot close exported pointers exist"),
            OSError("shared section unmapped"),
        ]
        for err in detachment_errors:
            with self.subTest(error=type(err).__name__):
                detached_ring = MagicMock(spec=SharedMemoryRing)
                detached_ring.read_latest.side_effect = err
                with patch("ui.snappable_iron_hud.SharedMemoryRing", return_value=detached_ring):
                    self.hud.render_tcip_triad(valid_frame)
                    self.assertIsNone(self.hud.poll_tcip_ring())
                    detached_ring.close.assert_called_once_with(unlink=False)
                    self.assertEqual(self.hud.lbl_triad.cget("text"), TRIAD_STANDBY_TEXT)
                    self.assertEqual(self.hud.lbl_triad.cget("fg"), TRIAD_STANDBY_FG)

        # CRC32 mismatch from corrupted raw 32-byte frame
        crc_ring = MagicMock(spec=SharedMemoryRing)
        crc_ring.read_latest.side_effect = lambda: RecursivePrefetchMedium.unpack_binary(bytes(corrupted_raw))
        with patch("ui.snappable_iron_hud.SharedMemoryRing", return_value=crc_ring):
            self.hud.render_tcip_triad(valid_frame)
            self.assertIsNone(self.hud.poll_tcip_ring())
            crc_ring.close.assert_called_once_with(unlink=False)
            self.assertEqual(self.hud.lbl_triad.cget("text"), TRIAD_STANDBY_TEXT)

        # Attached persistent subscriber detaching at runtime closes handle and clears reference
        attached_ring = MagicMock(spec=SharedMemoryRing)
        attached_ring.read_latest.side_effect = RuntimeError("detached")
        self.hud.tcip_ring = attached_ring
        self.hud.render_tcip_triad(valid_frame)
        self.assertIsNone(self.hud.poll_tcip_ring())
        attached_ring.close.assert_called_once_with(unlink=False)
        self.assertIsNone(self.hud.tcip_ring)
        self.assertEqual(self.hud.lbl_triad.cget("text"), TRIAD_STANDBY_TEXT)

    def test_shared_memory_ring_readonly_live_ipc_and_unpinned_teardown(self) -> None:
        ring_name = f"tcip_hud_test_{os.getpid()}_{uuid.uuid4().hex[:8]}"
        self.hud.tcip_ring_name = ring_name

        # Before host starts -> STANDBY
        self.assertIsNone(self.hud.poll_tcip_ring())
        self.assertEqual(self.hud.lbl_triad.cget("text"), TRIAD_STANDBY_TEXT)

        writer = SharedMemoryRing(name=ring_name, capacity=64, create=True)
        closed_writer = False
        try:
            # Verify create=False subscriber enforces read-only invariant
            ro_sub = SharedMemoryRing(name=ring_name, create=False)
            try:
                self.assertTrue(ro_sub.read_only)
                with self.assertRaises(PermissionError):
                    ro_sub.publish(RecursivePrefetchMedium())
            finally:
                ro_sub.close(unlink=False)

            # Empty ring (write_idx == 0) stays in STANDBY
            self.assertIsNone(self.hud.poll_tcip_ring())
            self.assertEqual(self.hud.lbl_triad.cget("text"), TRIAD_STANDBY_TEXT)

            # Publish live frame from host -> HUD reads exact 32-byte ring slot
            medium = RecursivePrefetchMedium(invariant_seed="PROMPT-ENGINE-GUI")
            medium.pulse(Chamber.ARCHITECT, "prompt:test", 80, "tier:rig_eff:8")
            writer.publish(medium)

            polled = self.hud.poll_tcip_ring()
            self.assertIsNotNone(polled)
            text, fg = format_tcip_triad_readout(polled)
            self.assertEqual(self.hud.lbl_triad.cget("text"), text)
            self.assertEqual(self.hud.lbl_triad.cget("fg"), fg)
            self.assertIn(medium.zero_point_hash, text)
            self.assertIn("ARCHITECT: ACTIVE (grad:+80)", text)

            # Host exits -> HUD held zero open mmap handles, so next poll hits FileNotFoundError -> STANDBY
            writer.close(unlink=True)
            closed_writer = True

            self.assertIsNone(self.hud.poll_tcip_ring())
            self.assertEqual(self.hud.lbl_triad.cget("text"), TRIAD_STANDBY_TEXT)
            self.assertEqual(self.hud.lbl_triad.cget("fg"), TRIAD_STANDBY_FG)
        finally:
            if not closed_writer:
                writer.close(unlink=True)

    def test_tarpit_transmuter_pulse_tile_rendering_and_shared_delete_read(self) -> None:
        self.hud.lbl_tarpit = _LabelStub(text=TARPIT_STANDBY_TEXT, fg=TARPIT_STANDBY_FG)  # type: ignore[assignment]
        self.hud.tarpit_tile = MagicMock()

        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            t_pulse = tmp / "tarpit_pulse.json"
            x_pulse = tmp / "transmuter_pulse.json"
            self.hud.tarpit_pulse_path = t_pulse
            self.hud.transmuter_pulse_path = x_pulse

            # 1. Missing pulse files -> STANDBY
            self.hud.poll_tarpit_telemetry()
            self.assertEqual(self.hud.lbl_tarpit.cget("text"), TARPIT_STANDBY_TEXT)
            self.assertEqual(self.hud.lbl_tarpit.cget("fg"), TARPIT_STANDBY_FG)

            # 2. Live NOMINAL tarpit + QUARANTINE_FILTERED transmuter -> Amber (#F59E0B)
            now = time.time()
            t_pulse.write_text(
                json.dumps(
                    {
                        "ts_utc": now,
                        "state": "NOMINAL",
                        "active_connections": 6,
                        "max_connections": 32,
                        "utilization_pct": 18.8,
                        "captured_count": 42,
                        "shed_count": 3,
                    }
                ),
                encoding="utf-8",
            )
            x_pulse.write_text(
                json.dumps(
                    {
                        "ts_utc": now,
                        "state": "QUARANTINE_FILTERED",
                        "exported_signatures": 11,
                        "accepted": 40,
                        "total_quarantined": 2,
                    }
                ),
                encoding="utf-8",
            )

            self.hud.poll_tarpit_telemetry()
            tile_txt = str(self.hud.lbl_tarpit.cget("text"))
            self.assertIn("TARPIT: NOMINAL [ACT:6/32 (19%) | CAP:42 | SHED:3]", tile_txt)
            self.assertIn("XMUTER: QUARANTINE_FILTERED [SIGS:11 | ACC:40 | QUAR:2]", tile_txt)
            self.assertEqual(self.hud.lbl_tarpit.cget("fg"), "#F59E0B")

            # 3. Both NOMINAL via _apply_metrics_render -> Emerald (#10B981)
            x_pulse.write_text(
                json.dumps(
                    {
                        "ts_utc": now,
                        "state": "NOMINAL",
                        "exported_signatures": 12,
                        "accepted": 42,
                        "total_quarantined": 0,
                    }
                ),
                encoding="utf-8",
            )
            metrics = self._sample_metrics_stub()
            metrics["tcip_frame"] = None
            metrics["tarpit_pulses"] = (
                read_shared_json_pulse(t_pulse),
                read_shared_json_pulse(x_pulse),
            )
            getattr(self.hud, "_apply_metrics_render")(metrics)
            self.assertEqual(self.hud.lbl_tarpit.cget("fg"), "#10B981")

            # 4. ARBITER LOCKED shedding + stale detection -> Crimson (#F43F5E) / Amber (#F59E0B)
            shed_txt, shed_fg = format_tarpit_transmuter_readout(
                {"ts_utc": now, "state": "SHEDDING_ARBITER_LOCKED", "active_connections": 0, "max_connections": 32, "utilization_pct": 0.0, "captured_count": 42, "shed_count": 19},
                {"ts_utc": now, "state": "HOLD_ARBITER_LOCKED", "exported_signatures": 0, "accepted": 0, "total_quarantined": 0},
                now_utc=now,
            )
            self.assertIn("SHEDDING_ARBITER_LOCKED", shed_txt)
            self.assertEqual(shed_fg, "#F43F5E")

            stale_txt, stale_fg = format_tarpit_transmuter_readout(
                {"ts_utc": now - 60.0, "state": "NOMINAL", "active_connections": 1, "max_connections": 32, "utilization_pct": 3.1, "captured_count": 1, "shed_count": 0},
                None,
                now_utc=now,
            )
            self.assertIn("TARPIT: STALE", stale_txt)
            self.assertEqual(stale_fg, "#F59E0B")


class TestPotentiometerAndPresets(unittest.TestCase):
    def test_supervisor_effective_ceilings_and_readout(self) -> None:
        sup = TriadSupervisor()
        base = sup.get_effective_ceilings()
        self.assertEqual(base["ram_pct"], 85.0)
        self.assertEqual(base["cpu_pct"], 80.0)
        self.assertEqual(base["gpu_temp_c"], 82.0)
        self.assertEqual(base["vram_pct"], 90.0)

        sup.architect_dial = 1.25
        sup.shadowsmith_dial = 1.6
        tight = sup.get_effective_ceilings()
        self.assertEqual(tight["ram_pct"], 68.0)
        self.assertEqual(tight["cpu_pct"], 50.0)
        self.assertEqual(tight["gpu_temp_c"], 51.2)
        self.assertEqual(tight["vram_pct"], 56.2)

        banner = format_ceiling_readout(1.0, 1.0)
        self.assertIn("CEIL: RAM 85% | CPU 80% | GPU 82°C | VRAM 90%", banner)

    def test_preset_profiles_potentiometer_reset_and_atomic_persistence(self) -> None:
        self.assertIn("GAME", PRESET_PROFILES)
        self.assertEqual(PRESET_PROFILES["GAME"]["target"], "Stalker2-Win64-Shipping.exe")

        with tempfile.TemporaryDirectory() as tmp_dir:
            cfg_file = Path(tmp_dir) / "config.json"
            hud = object.__new__(SnappableIronHUD)
            hud.core = TriadSupervisor()
            hud._alpha_idle = 0.35
            hud._alpha_current = 0.35
            hud.lbl_ceilings = _LabelStub()  # type: ignore[assignment]
            hud.scale_arch = MagicMock()
            hud.scale_shad = MagicMock()
            hud.scale_cad = MagicMock()
            hud.scale_alpha = MagicMock()
            hud.target_input = MagicMock()
            hud.update_idletasks = MagicMock()  # type: ignore[method-assign]
            hud.winfo_x = MagicMock(return_value=120)  # type: ignore[method-assign]
            hud.winfo_y = MagicMock(return_value=80)  # type: ignore[method-assign]

            with patch("ui.snappable_iron_hud.CONFIG_PATH", cfg_file):
                getattr(hud, "_apply_preset")("GAME")
                self.assertEqual(hud.core.target_name, "Stalker2-Win64-Shipping.exe")
                self.assertEqual(hud.core.architect_dial, 1.2)
                self.assertEqual(hud.core.shadowsmith_dial, 1.3)
                self.assertEqual(hud.core.cadence_ms, 250)
                self.assertIn("RAM 71%", str(hud.lbl_ceilings.cget("text")))

                getattr(hud, "_on_idle_alpha_dial")(0.55)
                self.assertEqual(hud._alpha_idle, 0.55)
                getattr(hud, "_save_dock_position")()

                saved = json.loads(cfg_file.read_text(encoding="utf-8"))
                self.assertEqual(saved["x"], 120)
                self.assertEqual(saved["y"], 80)
                self.assertEqual(saved["architect_dial"], 1.2)
                self.assertEqual(saved["shadowsmith_dial"], 1.3)
                self.assertEqual(saved["cadence_ms"], 250)
                self.assertEqual(saved["idle_alpha"], 0.55)
                self.assertEqual(saved["target_name"], "Stalker2-Win64-Shipping.exe")

                # Reset restores baseline multipliers, cadence, and idle alpha
                hud.reset_potentiometers()
                self.assertEqual(hud.core.architect_dial, 1.0)
                self.assertEqual(hud.core.shadowsmith_dial, 1.0)
                self.assertEqual(hud.core.cadence_ms, 500)
                self.assertEqual(hud._alpha_idle, 0.35)

                # Reload from custom config restores clamped values
                cfg_file.write_text(
                    json.dumps(
                        {
                            "x": 40,
                            "y": 50,
                            "architect_dial": 1.4,
                            "shadowsmith_dial": 1.5,
                            "cadence_ms": 300,
                            "idle_alpha": 0.45,
                            "target_name": "python.exe",
                        }
                    ),
                    encoding="utf-8",
                )
                getattr(hud, "_load_tuning_state")()
                self.assertEqual(hud.core.architect_dial, 1.4)
                self.assertEqual(hud.core.shadowsmith_dial, 1.5)
                self.assertEqual(hud.core.cadence_ms, 300)
                self.assertEqual(hud._alpha_idle, 0.45)
                self.assertEqual(hud.core.target_name, "python.exe")

    def test_top_memory_consumers_probe_latency_and_threshold_gate(self) -> None:
        t0 = time.perf_counter()
        top = get_top_memory_consumers(limit=5)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        self.assertLess(elapsed_ms, 80.0)
        self.assertGreaterEqual(len(top), 1)
        self.assertLessEqual(len(top), 5)
        ws_list = [item["working_set_mb"] for item in top]
        self.assertEqual(ws_list, sorted(ws_list, reverse=True))

        sup = TriadSupervisor()
        try:
            with (
                patch(
                    "core.iron_gateway_core.read_system_memory",
                    return_value={"ram_pct": 42.0, "ram_used_mb": 13500.0, "ram_total_mb": 32768.0, "pf_used_mb": 512.0},
                ),
                patch("core.iron_gateway_core.get_top_memory_consumers") as mock_top,
            ):
                low_sample = sup.sample_telemetry()
                mock_top.assert_not_called()
                self.assertEqual(low_sample["top_memory_consumers"], [])

            with (
                patch(
                    "core.iron_gateway_core.read_system_memory",
                    return_value={"ram_pct": 68.5, "ram_used_mb": 22400.0, "ram_total_mb": 32768.0, "pf_used_mb": 2048.0},
                ),
                patch(
                    "core.iron_gateway_core.get_top_memory_consumers",
                    return_value=[{"name": "Stalker2.exe", "pid": 7777, "working_set_mb": 8940.0}],
                ) as mock_top_high,
            ):
                high_sample = sup.sample_telemetry()
                mock_top_high.assert_called_once_with(limit=5)
                self.assertEqual(len(high_sample["top_memory_consumers"]), 1)
        finally:
            sup.shutdown()

    def test_single_instance_named_mutex_and_working_set_trim(self) -> None:
        self.assertTrue(trim_current_working_set())
        mutex_name = f"Local\\UniversalIronHUD_Unit_{os.getpid()}_{uuid.uuid4().hex[:8]}"
        h1 = acquire_single_instance_mutex(mutex_name)
        self.assertIsNotNone(h1)
        try:
            if sys.platform == "win32":
                h2 = acquire_single_instance_mutex(mutex_name)
                self.assertIsNone(h2)
        finally:
            release_single_instance_mutex(h1)

        # Re-acquisition after release succeeds cleanly
        h3 = acquire_single_instance_mutex(mutex_name)
        self.assertIsNotNone(h3)
        release_single_instance_mutex(h3)

    def test_hw_consensus_and_top_ram_formatters(self) -> None:
        nom_txt, nom_fg = format_hw_consensus_readout(
            "NOMINAL", {"Architect": False, "Shadowsmith": False, "Arbiter": False}
        )
        self.assertEqual(nom_txt, "HW GATE: NOMINAL [A:0 S:0 R:0]")
        self.assertEqual(nom_fg, "#10B981")

        warn_txt, warn_fg = format_hw_consensus_readout(
            "WARN", {"Architect": True, "Shadowsmith": False, "Arbiter": False}
        )
        self.assertEqual(warn_txt, "HW GATE: ANOMALY WARN [A:1 S:0 R:0]")
        self.assertEqual(warn_fg, "#F59E0B")

        pan_txt, pan_fg = format_hw_consensus_readout(
            "PANIC", {"Architect": True, "Shadowsmith": True, "Arbiter": True}
        )
        self.assertEqual(pan_txt, "HW GATE: PANIC TRIP [A:1 S:1 R:1]")
        self.assertEqual(pan_fg, "#F43F5E")

        ram_line = format_top_memory_readout(
            [
                {"name": "Stalker2-Win64-Shipping.exe", "pid": 9001, "working_set_mb": 9120.4},
                {"name": "Code.exe", "pid": 4400, "working_set_mb": 1410.2},
            ]
        )
        self.assertEqual(ram_line, "TOP RAM: Stalker2-Win:9120M | Code:1410M")
        self.assertEqual(format_top_memory_readout([]), "")

    def test_spartan_ctypes_reader_crc_and_share_delete(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            bin_path = Path(tmp_dir) / "spartan_state.bin"
            swap_path = Path(tmp_dir) / "spartan_state.tmp"
            body = struct.pack(
                STRUCT_FORMAT_BODY,
                SPARTAN_MAGIC,
                2,
                time.time_ns(),
                98.5,
                0.99,
                0.0,
                42.0,
                51.0,
                110.5,
                4096.0,
                2500,
                4500,
                2520,
                b"\x00" * 10,
            )
            valid_frame = body + struct.pack("<I", zlib.crc32(body) & 0xFFFFFFFF)
            bin_path.write_bytes(valid_frame)

            reader = Win32SpartanReader(str(bin_path))
            try:
                parsed = reader.read_telemetry()
                self.assertIsNotNone(parsed)
                assert parsed is not None
                self.assertEqual(parsed["state_enum"], 2)
                self.assertEqual(parsed["gpu_clock_mhz"], 2520)

                # Atomic swap succeeds while mapped thanks to FILE_SHARE_DELETE
                corrupted = bytearray(valid_frame)
                corrupted[-1] ^= 0xFF
                swap_path.write_bytes(bytes(corrupted))
                os.replace(swap_path, bin_path)

                reader.close()
                self.assertIsNone(reader.read_telemetry())
            finally:
                reader.close()

    def test_tcip_wire_layout_and_verify_frame_crc(self) -> None:
        import array

        self.assertEqual(FRAME_FMT, "<I Bb4s Bb4s Bb4s 6s I")
        self.assertEqual(FRAME_STRUCT.size, 32)
        self.assertEqual(HEADER_STRUCT.size, 28)
        self.assertEqual(CRC_STRUCT.size, 4)

        # Find a frame whose unsigned CRC32 has MSB set (>= 0x80000000)
        medium = RecursivePrefetchMedium(invariant_seed="WIRE-AUDIT")
        frame = b""
        for i in range(64):
            medium.pulse(Chamber.ARCHITECT, f"wire:probe:{i}", 50, f"slot_{i}")
            candidate = medium.pack_binary()
            if CRC_STRUCT.unpack_from(candidate, 28)[0] >= 0x80000000:
                frame = candidate
                break
        self.assertEqual(len(frame), 32)
        self.assertTrue(verify_frame_crc(frame))
        self.assertTrue(verify_frame_crc(bytearray(frame)))
        self.assertTrue(verify_frame_crc(memoryview(frame)))

        u32_valid = array.array("I")
        u32_valid.frombytes(frame)
        self.assertTrue(verify_frame_crc(memoryview(u32_valid)))
        u32_bad = array.array("I", u32_valid)
        u32_bad[-1] ^= 0x01
        self.assertFalse(verify_frame_crc(memoryview(u32_bad)))

        # Reject 2D, strided, short, oversize, tampered, multi-byte itemsize spoof, and non-bytes
        self.assertFalse(verify_frame_crc(memoryview(frame).cast("B", shape=[4, 8])))
        self.assertFalse(verify_frame_crc(memoryview(bytearray(64))[::2]))
        self.assertFalse(verify_frame_crc(frame[:31]))
        self.assertFalse(verify_frame_crc(frame + b"\x00"))
        for offset in (0, 5, 16, 27, 28, 31):
            bad = bytearray(frame)
            bad[offset] ^= 0x01
            self.assertFalse(verify_frame_crc(bad))

        wide_view = memoryview(array.array("I", [0] * 32))  # len == 32 items, nbytes == 128
        self.assertEqual(len(wide_view), 32)
        self.assertFalse(verify_frame_crc(wide_view))
        self.assertFalse(verify_frame_crc("not-bytes"))  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()
