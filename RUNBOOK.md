# Universal Iron HUD — System Runbook & Operational Reference

---

## 1. Physical Directory & File Topology

Base Root: `B:\UniversalIronHUD`

```text
B:\UniversalIronHUD\
├── Launch_HUD.bat                    # Non-blocking launcher (pythonw.exe wrapper)
├── Telematry_Validator.py            # Out-of-band CRC32 hardware state validator
├── core\
│   ├── iron_gateway_core.py          # Win32 probes, Triad consensus, process inspection/kill
│   ├── nvml_probe.py                 # Direct ctypes interface to System32\nvml.dll (RTX 4080)
│   ├── spartan_ctypes_reader.py      # 64-byte Win32 MapViewOfFile Spartan IPC reader
│   └── triad_prefetch_medium.py      # 32-byte TCIP SharedMemoryRing IPC & CRC32 verifier
├── ui\
│   └── snappable_iron_hud.py         # Tkinter overlay, DPI-v2, snapping, hover alpha, potentiometers
├── scripts\
│   ├── Register_HUD_Logon.ps1        # Task Scheduler setup (silent execution at logon)
│   ├── Register_Supervisor.ps1       # Headless supervisor registration
│   └── Stress_Test_Hotkeys.ps1       # 50-cycle Win32 Alt+` hotkey burst harness
└── tests\
    └── test_hud_suite.py             # Unit & integration test suite
```

---

## 2. Registry, Task Scheduler & Windows API Contracts

### Task Scheduler Registration

* **Task Name:** `UniversalIronHUD_AutoLaunch`
* **Trigger:** `AtLogOn` (Current interactive user session)
* **Execution Target:** `cmd.exe /c ""B:\UniversalIronHUD\Launch_HUD.bat""`
* **Working Directory:** `B:\UniversalIronHUD`
* **Run Level:** Medium integrity (matches desktop graphical session for per-monitor DPI-v2 compliance)

### Registry Keys (Implicit & OS Native)

The Iron HUD requires **zero custom registry writes**, running completely dependency-free via standard Win32 kernel calls. If startup execution via Run keys is chosen instead of Task Scheduler, the canonical target path is:

* **Hive:** `HKCU:\Software\Microsoft\Windows\CurrentVersion\Run`
* **Entry:** `UniversalIronHUD` = `B:\UniversalIronHUD\Launch_HUD.bat`

### Win32 API Invariants

* **DPI Context:** `SetProcessDpiAwarenessContext(c_void_p(-4))` (`PER_MONITOR_AWARE_V2`) locked prior to Tk initialization.
* **Surface Attributes:** `WS_EX_TOOLWINDOW (0x80)` and `~WS_EX_APPWINDOW (0x40000)` applied to strip taskbar footprint and Alt+Tab cycling.
* **Coordinate Mapping:** `MonitorFromWindow(hwnd, 2)` + `GetMonitorInfoW` for dynamic work area (`rcWork`) bounds check across multi-display setups.
* **NVML Alignment:** `nvmlDeviceGetCurrentClocksThrottleReasons` mapped strictly to `ctypes.c_ulonglong` (64-bit AMD64 ABI).

---

## 3. Operational Maintenance & Diagnostic Commands

Run all diagnostics from an elevated or standard PowerShell session:

### Lifecycle & Verification

```powershell
# 1. Launch the HUD in detached background mode
Start-Process -FilePath "B:\UniversalIronHUD\Launch_HUD.bat"

# 2. Inspect active runtime vitals (PID, Memory, Threads, CPU)
Get-CimInstance Win32_Process -Filter "Name = 'pythonw.exe' or Name = 'python.exe'" |
    Where-Object { $_.CommandLine -match 'snappable_iron_hud' } |
    ForEach-Object {
        $p = Get-Process -Id $_.ProcessId -ErrorAction SilentlyContinue
        [PSCustomObject]@{
            PID           = $_.ProcessId
            Name          = $_.Name
            WorkingSet_MB = [math]::Round($p.WorkingSet64 / 1MB, 2)
            PrivateMem_MB = [math]::Round($p.PrivateMemorySize64 / 1MB, 2)
            Threads       = $p.Threads.Count
            CPUTime_s     = [math]::Round($p.CPU, 2)
        }
    }
```

### Scheduled Task Operations

```powershell
# Query logon task status
Get-ScheduledTask -TaskName "UniversalIronHUD_AutoLaunch" | 
    Select-Object TaskName, State, @{Name="Triggers"; Expression={$_.Triggers.CimSystemProperties.ClassName}}

# Force-trigger the scheduled task immediately
Start-ScheduledTask -TaskName "UniversalIronHUD_AutoLaunch"

# Unregister / remove the logon task
Unregister-ScheduledTask -TaskName "UniversalIronHUD_AutoLaunch" -Confirm:$false
```

### Emergency Teardown & Health Audit

```powershell
# Gracefully stop running HUD instances without touching the background engine
Get-CimInstance Win32_Process -Filter "Name = 'pythonw.exe' or Name = 'python.exe'" |
    Where-Object { $_.CommandLine -match 'snappable_iron_hud' } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force }

# Dry-run test of NVML GPU probes and throttle bitmask decoder
python -c @"
import sys
sys.path.insert(0, r'B:\UniversalIronHUD')
from core.nvml_probe import NVMLDriverProbe
p = NVMLDriverProbe()
print('GPU Telemetry:', p.sample_gpu_vitals())
p.shutdown()
"@
```

---

## 4. Consensus & Throttle Matrix

### Triad Evaluation Rules

* **Architect Node:** Bounds physical memory usage against strictness factor:
  $$\text{RAM Ceiling} = \frac{85.0\%}{\text{architect\_dial}}$$
* **Shadowsmith Node:** Bounds CPU usage ($80.0\% / S$), GPU die thermals ($82.0^\circ\text{C} / S$), VRAM allocation ($90.0\% / S$), and evaluates destructive GPU throttle reasons via $O(1)$ set intersection (`active_throttle_flags & DESTRUCTIVE_THROTTLE_REASONS`).
* **Arbiter Node:** Compound circuit evaluating simultaneous memory and thermal/compute pressure:
  $$\text{RAM} > \frac{75.0\%}{A} \quad \text{AND} \quad \left(\text{CPU} > \frac{65.0\%}{S} \;\lor\; \text{Temp} > 75^\circ\text{C} \;\lor\; \text{Destructive Throttle}\right)$$

### Hardware Bitmask & State Mapping

| Hardware Flag / State | NVML Bitmask | Supervisor Action | Surface Visual Cue |
| :--- | :--- | :--- | :--- |
| **`IDLE`** | `0x00000001` | Benign desktop power gating. Filtered by `DESTRUCTIVE_THROTTLE_REASONS`. | Muted text (`#64748B`) — `THROT: NONE` |
| **`PWR_CAP`** | `0x00000004` / `0x00000080` | Trips Shadowsmith and compound Arbiter. | Crimson text (`#F43F5E`) — `THROT: PWR_CAP` |
| **`HW_SLOW`** | `0x00000008` | Trips Shadowsmith and compound Arbiter. | Crimson text (`#F43F5E`) — `THROT: HW_SLOW` |
| **`THERMAL`** | `0x00000020` / `0x00000040` | Trips Shadowsmith and compound Arbiter. | Crimson text (`#F43F5E`) — `THROT: THERMAL` |
| **Nominal (0 Trips)** | All nodes inactive | Normal background monitoring. | Emerald (`#10B981`) — `TRIAD: NOMINAL [A:0 S:0 R:0]` |
| **1-of-3 Trip** | Single node trip | Anomaly warning state. | Amber (`#F59E0B`) — `TRIAD: ANOMALY WARN` |
| **2-of-3 Quorum** | Quorum reached | Emergency circuit break. | Crimson (`#F43F5E`) — `TRIAD: PANIC TRIP` |

---

## 5. Comprehensive NVML Bitfield Specification

The NVIDIA Management Library (`nvmlDeviceGetCurrentClocksThrottleReasons`) outputs a 64-bit bitmask (`ctypes.c_ulonglong`). The complete bitfield architecture and Triad node dispatch classification are documented below:

| NVML Constant Identifier | Hex Value | Decimal Bit | Classification | Triad Dispatch Impact | Engineering Meaning |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `NVML_CLOCKS_THROTTLE_REASON_GPU_IDLE` | `0x0000000000000001` | Bit 0 | Benign / Gated | Ignored (Filtered) | Core idling or base desktop P-State downclock. Normal condition. |
| `NVML_CLOCKS_THROTTLE_REASON_APPLICATIONS_CLOCKS_SETTING` | `0x0000000000000002` | Bit 1 | Informational | Ignored | Clocks throttled to user/application configured limits. |
| `NVML_CLOCKS_THROTTLE_REASON_SW_POWER_CAP` | `0x0000000000000004` | Bit 2 | **Destructive** | Trips Shadowsmith + Arbiter | Software power cap clamp (`PWR_CAP`). Exceeded configured TDP envelope. |
| `NVML_CLOCKS_THROTTLE_REASON_HW_SLOWDOWN` | `0x0000000000000008` | Bit 3 | **Destructive** | Trips Shadowsmith + Arbiter | Hardware slowdown (`HW_SLOW`). Physical sensor trip or power surge protection. |
| `NVML_CLOCKS_THROTTLE_REASON_SYNC_BOOST` | `0x0000000000000010` | Bit 4 | Informational | Ignored | Sync boost throttling across multi-GPU cluster. |
| `NVML_CLOCKS_THROTTLE_REASON_SW_THERMAL_SLOWDOWN` | `0x0000000000000020` | Bit 5 | **Destructive** | Trips Shadowsmith + Arbiter | Software thermal slowdown (`THERMAL`). Lowering clocks to arrest thermal rise. |
| `NVML_CLOCKS_THROTTLE_REASON_HW_THERMAL_SLOWDOWN` | `0x0000000000000040` | Bit 6 | **Destructive** | Trips Shadowsmith + Arbiter | Hardware thermal emergency (`THERMAL`). Critical threshold exceeded. |
| `NVML_CLOCKS_THROTTLE_REASON_HW_POWER_BRAKE_SLOWDOWN` | `0x0000000000000080` | Bit 7 | **Destructive** | Trips Shadowsmith + Arbiter | External power brake tripped (`PWR_CAP`). PSU rail drop or power spike trip. |
| `NVML_CLOCKS_THROTTLE_REASON_DISPLAY_CLOCK_SETTING` | `0x0000000000000100` | Bit 8 | Informational | Ignored | Clocks adjusted dynamically for active display refresh/resolution. |

---

## 6. Triad Consensus Truth Table & Circuit Logic

Triad consensus operates via democratic 3-node voting:

* **$A$** = Architect Node (RAM / PageFile bound)
* **$S$** = Shadowsmith Node (CPU load / GPU thermals / VRAM / Hardware throttles)
* **$R$** = Arbiter Node (Compound pressure resolver)

$$\text{Verdict} = \begin{cases}
\text{PANIC} & \text{if } (A + S + R) \ge 2 \\
\text{WARN} & \text{if } (A + S + R) = 1 \\
\text{NOMINAL} & \text{if } (A + S + R) = 0
\end{cases}$$

### Complete Consensus Truth Table

| State # | Architect ($A$) | Shadowsmith ($S$) | Arbiter ($R$) | Active Vote Count | Consensus Verdict | UI Status Text | UI Accent Color |
| :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **0** | 0 | 0 | 0 | 0 | **`NOMINAL`** | `TRIAD: NOMINAL [A:0 S:0 R:0]` | Emerald (`#10B981`) |
| **1** | 0 | 1 | 0 | 1 | **`WARN`** | `TRIAD: ANOMALY WARN [A:0 S:1 R:0]` | Amber (`#F59E0B`) |
| **2** | 1 | 0 | 0 | 1 | **`WARN`** | `TRIAD: ANOMALY WARN [A:1 S:0 R:0]` | Amber (`#F59E0B`) |
| **3** | 0 | 0 | 1 | 1 | **`WARN`** | `TRIAD: ANOMALY WARN [A:0 S:0 R:1]` | Amber (`#F59E0B`) |
| **4** | 1 | 1 | 0 | 2 | **`PANIC`** | `TRIAD: PANIC TRIP [A:1 S:1 R:0]` | Crimson (`#F43F5E`) |
| **5** | 1 | 0 | 1 | 2 | **`PANIC`** | `TRIAD: PANIC TRIP [A:1 S:0 R:1]` | Crimson (`#F43F5E`) |
| **6** | 0 | 1 | 1 | 2 | **`PANIC`** | `TRIAD: PANIC TRIP [A:0 S:1 R:1]` | Crimson (`#F43F5E`) |
| **7** | 1 | 1 | 1 | 3 | **`PANIC`** | `TRIAD: PANIC TRIP [A:1 S:1 R:1]` | Crimson (`#F43F5E`) |

### Circuit Properties & Invariants

1. **Quorum Requirement**: Exactly 2 or more affirmative votes ($A + S + R \ge 2$) are strictly required to enter `PANIC`.
2. **False-Positive Immunity**: A single isolated spike in CPU, RAM, or a transient hardware throttle cannot trip `PANIC` on its own ($0 + 1 + 0 = 1 \implies \text{WARN}$).
3. **Compound Lock**: Because the Arbiter evaluates compound conditions:
   $$R = \left(\text{RAM} > \frac{75\%}{A}\right) \land \left[\left(\text{CPU} > \frac{65\%}{S}\right) \lor (\text{Temp} > 75^\circ\text{C}) \lor \text{DestructiveThrottle}\right]$$
   Whenever $R$ trips due to thermal or hardware throttling while RAM is stressed, $S$ also trips simultaneously, ensuring the system transitions to state 5 or 7 (`PANIC`) without delay.

---

## 7. Multi-Monitor Coordinate Topology & Global Hotkey Hook

### Physical Display Boundary Topology

The HUD dynamically resolves all attached physical monitors using `EnumDisplayMonitors` combined with `GetMonitorInfoW` to map valid desktop work areas (`rcWork`):

* **Display 0 (Primary)**: WorkArea `(0, 0, 1366, 768)`
* **Display 1 (Secondary)**: WorkArea `(-301, -1080, 1619, 0)`

During window drag operations, `_on_drag` iterates across all detected monitor workareas. If the window's span intersects an adjacent display, edges clamp tightly to each monitor's respective coordinate boundary ($< 25\text{px}$ threshold) without coordinate drift or multi-DPI blur.

### Global Asynchronous Hotkey Toggle Hook

* **Key Binding:** `Alt+Grave` (Grave Accent / Tilde — `VK_OEM_3` `0xC0` with `MOD_ALT` `0x0001` | `MOD_NOREPEAT` `0x4000`)
* **Hook Mechanism:** Registered on a dedicated daemon thread via `user32.RegisterHotKey` with message dispatch pump (`GetMessageW` / `TranslateMessage` / `DispatchMessageW`) and 120 ms monotonic debounce.
* **State Transition:** Toggles window visibility between `withdraw()` and `deiconify()` via thread-safe `after_idle(self.toggle_visibility)`. When unhiding, reinstates `-topmost` and `WS_EX_TOOLWINDOW` styles, keeping the taskbar and Alt+Tab queue clean.
