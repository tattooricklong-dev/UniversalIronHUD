"""
Core telemetry & consensus package for Universal Iron HUD.
"""

from .iron_gateway_core import (
    TriadSupervisor,
    get_top_memory_consumers,
    inspect_targeted_process,
    read_system_cpu_times,
    read_system_memory,
    terminate_target_processes,
    trim_current_working_set,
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
    verify_frame_crc,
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
    "get_top_memory_consumers",
    "inspect_targeted_process",
    "read_system_cpu_times",
    "read_system_memory",
    "terminate_target_processes",
    "trim_current_working_set",
    "verify_frame_crc",
]
