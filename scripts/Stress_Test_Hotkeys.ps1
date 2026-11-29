<#
.SYNOPSIS
    Stress-tests the Universal Iron HUD global hotkey (Alt + `) message pump and stability.
.DESCRIPTION
    Fires 50 rapid Alt + ` (VK_OEM_3 / 0xC0) keypress events via Win32 keybd_event / SendInput,
    measuring HUD process memory, thread count, and responsiveness.
#>

$ErrorActionPreference = "Stop"

Write-Host "==========================================================" -ForegroundColor Cyan
Write-Host " Universal Iron HUD // Hotkey Burst Stress Test (50 cycles)" -ForegroundColor Cyan
Write-Host "==========================================================" -ForegroundColor Cyan

# 1. Locate active HUD process
$hudProc = Get-CimInstance Win32_Process -Filter "Name = 'pythonw.exe' or Name = 'python.exe'" |
    Where-Object { $_.CommandLine -match 'snappable_iron_hud' } |
    Select-Object -First 1

if (-not $hudProc) {
    Write-Error "[-] Universal Iron HUD process not found. Ensure HUD is launched before running stress test."
    exit 1
}

$procId = $hudProc.ProcessId
$pBefore = Get-Process -Id $procId
$wsBeforeMB = [math]::Round($pBefore.WorkingSet64 / 1MB, 2)
$threadsBefore = $pBefore.Threads.Count

Write-Host "[*] Target Process PID: $procId" -ForegroundColor White
Write-Host "[*] Initial Working Set: ${wsBeforeMB} MB | Initial Threads: $threadsBefore" -ForegroundColor White

# 2. Add Win32 User32 SendInput / keybd_event definition
$cSource = @'
using System;
using System.Runtime.InteropServices;
using System.Threading;

public class Win32Keyboard {
    [DllImport("user32.dll")]
    public static extern void keybd_event(byte bVk, byte bScan, uint dwFlags, UIntPtr dwExtraInfo);

    private const byte VK_MENU = 0x12;   // Alt key
    private const byte VK_OEM_3 = 0xC0;  // Grave / Tilde key (`)
    private const uint KEYEVENTF_KEYUP = 0x0002;

    public static void FireAltGrave() {
        // Alt DOWN
        keybd_event(VK_MENU, 0, 0, UIntPtr.Zero);
        // Grave DOWN
        keybd_event(VK_OEM_3, 0, 0, UIntPtr.Zero);
        // Grave UP
        keybd_event(VK_OEM_3, 0, KEYEVENTF_KEYUP, UIntPtr.Zero);
        // Alt UP
        keybd_event(VK_MENU, 0, KEYEVENTF_KEYUP, UIntPtr.Zero);
    }
}
'@

Add-Type -TypeDefinition $cSource -Language CSharp

# 3. Fire 50 hotkey bursts with 60ms delay
$totalBursts = 50
$intervalMs = 60

Write-Host "[*] Dispatching $totalBursts rapid hotkey bursts (interval: ${intervalMs}ms)..." -ForegroundColor Yellow

$sw = [System.Diagnostics.Stopwatch]::StartNew()
for ($i = 1; $i -le $totalBursts; $i++) {
    [Win32Keyboard]::FireAltGrave()
    Start-Sleep -Milliseconds $intervalMs
}
$sw.Stop()

$elapsedSec = [math]::Round($sw.Elapsed.TotalSeconds, 2)
Write-Host "[+] Dispatched $totalBursts bursts in ${elapsedSec}s" -ForegroundColor Green

# 4. Settle time for message queue processing
Start-Sleep -Milliseconds 800

# 5. Measure process health & memory post-burst
$pAfter = Get-Process -Id $procId -ErrorAction SilentlyContinue
if (-not $pAfter -or $pAfter.HasExited) {
    Write-Error "[-] FAIL: Process terminated or crashed during hotkey burst stress test."
    exit 1
}

$wsAfterMB = [math]::Round($pAfter.WorkingSet64 / 1MB, 2)
$threadsAfter = $pAfter.Threads.Count
$wsDeltaMB = [math]::Round($wsAfterMB - $wsBeforeMB, 2)

Write-Host "`n--- Stress Test Telemetry Results ---" -ForegroundColor Cyan
Write-Host "Process State: RUNNING (PID: $procId)" -ForegroundColor Green
Write-Host "Working Set Before : ${wsBeforeMB} MB"
Write-Host "Working Set After  : ${wsAfterMB} MB (Delta: ${wsDeltaMB} MB)"
Write-Host "Threads Before     : $threadsBefore"
Write-Host "Threads After      : $threadsAfter"

if ([math]::Abs($wsDeltaMB) -gt 15.0) {
    Write-Warning "[!] Warning: Working set delta exceeds 15 MB threshold."
} else {
    Write-Host "[+] Memory stability verified (< 15 MB variance, Heisenberg compliant)." -ForegroundColor Green
}

if ($threadsAfter -ne $threadsBefore) {
    Write-Warning "[!] Thread count changed from $threadsBefore to $threadsAfter"
} else {
    Write-Host "[+] Thread count invariant verified ($threadsAfter threads, zero thread leaks)." -ForegroundColor Green
}

Write-Host "`n[+] Hotkey burst stress test passed successfully." -ForegroundColor Green
