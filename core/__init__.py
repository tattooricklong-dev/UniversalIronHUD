"""
Core telemetry & consensus package for Universal Iron HUD.
"""

from .iron_gateway_core import (
    TriadSupervisor,
    read_system_memory,
    read_system_cpu_times,
    inspect_targeted_process,
    terminate_target_processes,
)
from .triad_prefetch_medium import (
    Chamber,
    ChamberFrame,
    FRAME_FMT,
    FRAME_SIZE,
    RecursivePrefetchMedium,
    SharedMemoryRing,
    SignalState,
    TCIP_RING_CAPACITY,
    TCIP_RING_NAME,
    TcipFrame,
)

__all__ = [
    "Chamber",
    "ChamberFrame",
    "FRAME_FMT",
    "FRAME_SIZE",
    "RecursivePrefetchMedium",
    "SharedMemoryRing",
    "SignalState",
    "TCIP_RING_CAPACITY",
    "TCIP_RING_NAME",
    "TcipFrame",
    "TriadSupervisor",
    "read_system_memory",
    "read_system_cpu_times",
    "inspect_targeted_process",
    "terminate_target_processes",
]
