# Universal Iron HUD & Consensus Supervisor

A standalone, ephemeral, zero-dependency Windows system instrument, hardware HUD, and Triad Consensus supervisor.

---

## Architecture & Design Invariants

- **Zero Third-Party Dependencies**: Standard library **Python 3.12+** with pure Win32 `ctypes` (`kernel32`, `user32`, `psapi`) and direct NVIDIA Management Library (`System32\nvml.dll`).
- **Zero Heisenberg Footprint**: Sub-60 MB working set enforced at startup via Win32 `K32EmptyWorkingSet`, 0.0% CPU overhead at idle, sub-5 ms polling tick, and conditional top-memory consumer inspection (`>= 65%` RAM).
- **Single-Instance Concurrency Guard**: Protected by Win32 Named Mutex (`Local\UniversalIronHUD_SingleInstance_Mutex`) and PID/TID-isolated atomic `config.json` replacement.
- **Volatile Telemetry & Atomic State**: Telemetry operates entirely in volatile heap/shared memory (`prompt_engine_tcip`, `spartan_state.bin`); only local window dock coordinates and potentiometer settings persist atomically via NTFS temp-swap (`config.json`, gitignored).
- **Dynamic Hover Opacity**: Smooth non-blocking alpha interpolation (`0.35` resting idle $\leftrightarrow$ `0.95` active hover) with child-widget pointer bounds verification.
- **DPI-v2 Awareness**: Bootstrapped via `SetProcessDpiAwarenessContext(-4)` (`PER_MONITOR_AWARE_V2`) before Tkinter initializes.
- **Taskbar Suppression**: Applies `WS_EX_TOOLWINDOW (0x80)` and strips `WS_EX_APPWINDOW (0x40000)` to remove the window from the taskbar and Alt+Tab queue.
- **Magnetic Snapping & Global Hotkey**: 25px edge threshold across multi-monitor work areas (`rcWork`) and 120 ms debounced `Alt+Grave` (`VK_OEM_3` / `0xC0`) global visibility toggle with deterministic `WM_QUIT` teardown.

---

## Topology

```text
B:\UniversalIronHUD\
├── Launch_HUD.bat                    # Non-blocking launcher (pythonw.exe wrapper)
├── README.md                         # Architecture, spec, and consensus matrix
├── RUNBOOK.md                        # Operational runbook, NVML bitfields, & truth table
├── Telematry_Validator.py            # Out-of-band CRC32 hardware state validator
├── core\
│   ├── __init__.py                   # Package exports
│   ├── iron_gateway_core.py          # Bare-metal probes, process hooks, Triad Consensus
│   ├── nvml_probe.py                 # Direct ctypes interface to System32\nvml.dll (RTX 4080)
│   ├── spartan_ctypes_reader.py      # 64-byte Win32 MapViewOfFile Spartan IPC reader
│   └── triad_prefetch_medium.py      # 32-byte TCIP-RPM SharedMemoryRing IPC & CRC32 codec
├── ui\
│   ├── __init__.py                   # Package exports
│   └── snappable_iron_hud.py         # Tkinter overlay, vector micro-bars, potentiometers
├── scripts\
│   ├── Launch_HUD.bat                # Subfolder launcher duplicate
│   ├── Register_HUD_Logon.ps1        # Task Scheduler setup (auto-launch at user logon)
│   ├── Register_Supervisor.ps1       # Headless supervisor registration
│   └── Stress_Test_Hotkeys.ps1       # 50-cycle Win32 Alt+` hotkey burst harness
└── tests\
    └── test_hud_suite.py             # Unit & integration test suite (Win32, TCIP, Tarpit, Dials)
```

---

## Consensus & Throttle Matrix

| Flag / State | NVML Bitmask | Triad Behavior | Surface Indicator |
| :--- | :--- | :--- | :--- |
| **`IDLE`** | `0x00000001` | Filtered out by `DESTRUCTIVE_THROTTLE_REASONS` (benign desktop power gating) | Muted (`#64748B`) |
| **`PWR_CAP`** | `0x00000004` / `0x00000080` | Trips Shadowsmith and compound Arbiter | Crimson (`#F43F5E`) |
| **`HW_SLOW`** | `0x00000008` | Trips Shadowsmith and compound Arbiter | Crimson (`#F43F5E`) |
| **`THERMAL`** | `0x00000020` / `0x00000040` | Trips Shadowsmith and compound Arbiter | Crimson (`#F43F5E`) |
| **1-of-3 Vote** | Single node trip | Single warning flag | Amber (`#F59E0B`) — `TRIAD: ANOMALY WARN` |
| **2-of-3 Quorum** | Any compound condition | State trips to `PANIC` | Crimson (`#F43F5E`) — `TRIAD: PANIC TRIP` |

### TCIP SharedMemoryRing (`prompt_engine_tcip`) HUD Readout

The HUD polling loop attaches a scoped read-only `SharedMemoryRing(name="prompt_engine_tcip", create=False)` subscriber to inspect the latest 32-byte CRC32-verified TCIP frame (`<I Bb4s Bb4s Bb4s 6s I`) without pinning Windows section handles:

- **Live Stream (`engine_gui.py` online)**: Renders `ARCHITECT`, `SHADOWSMITH`, and `ARBITER` states (`IDLE`, `ACTIVE`, `PREFETCHING`, `YIELDING`, `LOCKED`), signed gradients (`-100..+100`), cycle index, and 12-hex `zero_point_hash` (`#10B981` nominal, `#F59E0B` yielding, `#F43F5E` locked).
- **Offline / Detached (`engine_gui.py` offline or torn/detached buffer)**: Catches `FileNotFoundError` and runtime detachment errors cleanly, closes subscriber handles in `finally`, and falls back to `TRIAD: STANDBY [ENGINE OFFLINE]` (`#64748B`).

### Tarpit-Transmuter Live Absorption Tile (`TARPIT` / `XMUTER`)

The background poller reads `..\tarpit-transmuter\telemetry\tarpit_pulse.json` and `transmuter_pulse.json` off the Tkinter main thread using Win32 `CreateFileW` with `FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE` (`0x07`) so atomic `os.replace()` swaps in `lure_server.py` and `transmuter.py` never encounter `WinError 5`:

- **Nominal (`#10B981`)**: Displays active/max slow-drip descriptors, utilization %, captured/shed counters, and exported 12B `blake2b` threat-intel signature counts.
- **Backpressure / Quarantine / Stale (`#F59E0B`)**: Highlights `BACKPRESSURE_YIELDING` (`>= 80%` descriptor ceiling), `QUARANTINE_FILTERED`, `EXPORT_LOCKED_DEFERRED`, or stale pulse (>15s).
- **Arbiter Shedding (`#F43F5E`)**: Highlights `SHEDDING_ARBITER_LOCKED` / `HOLD_ARBITER_LOCKED` during `HTTP 503` load shedding.

### Sibling Repository Layout

```text
B:\
├── UniversalIronHUD\    # Bare-metal Windows telemetry HUD & Triad consensus supervisor
├── PromptEngine\        # Prompt compiler, parts_inverter.py, & front-bench rules
├── tcip-rpm\            # 32-byte SharedMemoryRing & RecursivePrefetchMedium
└── tarpit-transmuter\   # Bounded selectors tarpit & SQLite WAL threat-intel exporter
```

---

## Operational Commands

### Launch & Inspect Health

```powershell
# Launch windowless HUD
Start-Process -FilePath "B:\UniversalIronHUD\Launch_HUD.bat"

# Inspect active process vitals
Get-CimInstance Win32_Process -Filter "Name = 'pythonw.exe'" |
    Where-Object { $_.CommandLine -match 'snappable_iron_hud' } |
    ForEach-Object {
        $p = Get-Process -Id $_.ProcessId -ErrorAction SilentlyContinue
        [PSCustomObject]@{
            PID           = $_.ProcessId
            WorkingSet_MB = [math]::Round($p.WorkingSet64 / 1MB, 2)
            PrivateMem_MB = [math]::Round($p.PrivateMemorySize64 / 1MB, 2)
            Threads       = $p.Threads.Count
            CPUTime_s     = [math]::Round($p.CPU, 2)
        }
    }
```

### Out-of-Band NVML Diagnostics

```powershell
python -c @"
import sys; sys.path.insert(0, r'B:\UniversalIronHUD')
from core.nvml_probe import NVMLDriverProbe
p = NVMLDriverProbe()
v = p.sample_gpu_vitals()
print(f'Device     : {v[\"name\"]}')
print(f'Vitals     : {v[\"gpu_util_pct\"]}% GPU | {v[\"temp_c\"]}°C | {v[\"power_w\"]}W')
print(f'VRAM       : {v[\"vram_used_mb\"]:.1f} / {v[\"vram_total_mb\"]:.1f} MB ({v[\"vram_pct\"]:.1f}%)')
print(f'Clocks     : Core {v[\"clock_core_mhz\"]} MHz | Mem {v[\"clock_mem_mhz\"]} MHz')
print(f'Throttling : {v[\"throttle_flags\"]}')
p.shutdown()
"@
```

### Scheduled Task Auto-Launch Management

```powershell
# Register at logon
.\scripts\Register_HUD_Logon.ps1

# Verify task state
Get-ScheduledTask -TaskName "UniversalIronHUD_AutoLaunch"

# Unregister
Unregister-ScheduledTask -TaskName "UniversalIronHUD_AutoLaunch" -Confirm:$false
```

### Validation & Test Suite (Python 3.12+)

```powershell
# Compile-check all modules under strict dev/error flags
python -X dev -W error -m py_compile ui\snappable_iron_hud.py core\iron_gateway_core.py core\nvml_probe.py core\spartan_ctypes_reader.py core\triad_prefetch_medium.py Telematry_Validator.py

# Run unit & integration test suite (Win32 probes, TCIP ring, Tarpit tile, Potentiometers)
python -X dev -W error -m unittest discover -s tests -v

# Execute 50-cycle global hotkey burst stress harness against live HUD
powershell -ExecutionPolicy Bypass -File .\scripts\Stress_Test_Hotkeys.ps1
```
